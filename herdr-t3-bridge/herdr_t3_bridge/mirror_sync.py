"""Real-time PC-to-Phone conversation auto-mirror watcher & ticket store."""

from __future__ import annotations

import fcntl
import json
import os
import subprocess
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import build_merged_path
from .core_client import CoreClient, CoreError
from .registry import BindingRegistry, SessionBinding
from .session_resolver import find_transcript_by_id, parse_transcript_line, resolve_live_session

DEFAULT_MIRROR_STATE_PATH = os.path.expanduser("~/.local/state/herdr-t3-bridge/mirror-state.json")
TICKET_TTL_SEC = 90.0
PHONE_TURN_LEASE_SEC = 1800.0


@dataclass(frozen=True)
class CompletedTurn:
    user_text: str
    assistant_text: str
    end_offset: int


def _normalize_text(text: str) -> str:
    return (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()


class MirrorStateStore:
    """File-locked shared state between the background mirror watcher and `herdr-acp`."""

    def __init__(self, path: str = DEFAULT_MIRROR_STATE_PATH) -> None:
        self.path = os.path.expanduser(path)
        self.lock_path = self.path + ".lock"

    def _ensure_dir(self) -> None:
        parent = os.path.dirname(self.path)
        if parent:
            os.makedirs(parent, exist_ok=True)

    def _read_unlocked(self) -> dict[str, Any]:
        if not os.path.isfile(self.path):
            return {"active_phone_turns": {}, "tickets": []}
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if not isinstance(data, dict):
                return {"active_phone_turns": {}, "tickets": []}
            return {
                "active_phone_turns": dict(data.get("active_phone_turns") or {}),
                "tickets": list(data.get("tickets") or []),
            }
        except (OSError, ValueError):
            return {"active_phone_turns": {}, "tickets": []}

    def _write_unlocked(self, data: dict[str, Any]) -> None:
        self._ensure_dir()
        now = time.time()
        # Prune expired entries on every write
        active = {
            k: float(v)
            for k, v in (data.get("active_phone_turns") or {}).items()
            if isinstance(v, (int, float)) and float(v) > now
        }
        tickets = [
            t
            for t in (data.get("tickets") or [])
            if isinstance(t, dict) and float(t.get("expires_at") or 0.0) > now
        ]
        payload = {"active_phone_turns": active, "tickets": tickets}
        parent = os.path.dirname(self.path) or "."
        fd, tmp = tempfile.mkstemp(prefix=".mirror-", dir=parent, text=True)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False, indent=2)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.path)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def mark_phone_turn_active(self, binding_id: str, lease_sec: float = PHONE_TURN_LEASE_SEC) -> None:
        self._ensure_dir()
        with open(self.lock_path, "a+", encoding="utf-8") as lf:
            fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
            try:
                data = self._read_unlocked()
                data["active_phone_turns"][binding_id] = time.time() + lease_sec
                self._write_unlocked(data)
            finally:
                fcntl.flock(lf.fileno(), fcntl.LOCK_UN)

    def clear_phone_turn_active(self, binding_id: str) -> None:
        self._ensure_dir()
        with open(self.lock_path, "a+", encoding="utf-8") as lf:
            fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
            try:
                data = self._read_unlocked()
                data["active_phone_turns"].pop(binding_id, None)
                self._write_unlocked(data)
            finally:
                fcntl.flock(lf.fileno(), fcntl.LOCK_UN)

    def is_phone_turn_active(self, binding_id: str) -> bool:
        data = self._read_unlocked()
        exp = data["active_phone_turns"].get(binding_id)
        return isinstance(exp, (int, float)) and float(exp) > time.time()

    def enqueue_ticket(
        self,
        *,
        binding_id: str,
        user_text: str,
        assistant_text: str,
        end_offset: int,
        transcript_path: str,
        ttl_sec: float = TICKET_TTL_SEC,
    ) -> str:
        self._ensure_dir()
        tid = uuid.uuid4().hex
        now = time.time()
        with open(self.lock_path, "a+", encoding="utf-8") as lf:
            fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
            try:
                data = self._read_unlocked()
                data["tickets"].append({
                    "id": tid,
                    "binding_id": binding_id,
                    "user_text": _normalize_text(user_text),
                    "assistant_text": assistant_text,
                    "end_offset": int(end_offset),
                    "transcript_path": transcript_path,
                    "created_at": now,
                    "expires_at": now + ttl_sec,
                })
                self._write_unlocked(data)
            finally:
                fcntl.flock(lf.fileno(), fcntl.LOCK_UN)
        return tid

    def remove_ticket(self, ticket_id: str) -> None:
        self._ensure_dir()
        with open(self.lock_path, "a+", encoding="utf-8") as lf:
            fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
            try:
                data = self._read_unlocked()
                data["tickets"] = [t for t in data["tickets"] if t.get("id") != ticket_id]
                self._write_unlocked(data)
            finally:
                fcntl.flock(lf.fileno(), fcntl.LOCK_UN)

    def pop_matching_ticket(self, binding_id: str, incoming_user_text: str) -> dict[str, Any] | None:
        """Atomically pop the oldest matching mirror ticket for `(binding_id, incoming_user_text)`."""
        norm = _normalize_text(incoming_user_text)
        if not norm:
            return None
        self._ensure_dir()
        now = time.time()
        with open(self.lock_path, "a+", encoding="utf-8") as lf:
            fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
            try:
                data = self._read_unlocked()
                matched_idx = None
                for idx, t in enumerate(data["tickets"]):
                    if not isinstance(t, dict):
                        continue
                    if float(t.get("expires_at") or 0.0) <= now:
                        continue
                    if t.get("binding_id") == binding_id and _normalize_text(str(t.get("user_text") or "")) == norm:
                        matched_idx = idx
                        break
                if matched_idx is None:
                    return None
                ticket = data["tickets"].pop(matched_idx)
                self._write_unlocked(data)
                return ticket
            finally:
                fcntl.flock(lf.fileno(), fcntl.LOCK_UN)


def extract_completed_pc_turns(
    provider: str,
    transcript_path: str | None,
    *,
    byte_offset: int,
    include_final_turn: bool,
) -> list[CompletedTurn]:
    """Extract completed `(user, final_assistant, end_offset)` turns written after `byte_offset`.

    A turn followed by a subsequent `user` message is always complete.
    The trailing turn is only emitted when `include_final_turn` is True (terminal is idle/settled).
    """
    if not transcript_path or not os.path.isfile(transcript_path):
        return []
    try:
        file_size = os.path.getsize(transcript_path)
    except OSError:
        return []
    if byte_offset < 0 or byte_offset >= file_size:
        return []

    records: list[tuple[str, str, int, bool]] = []  # (kind, text, line_end_offset, is_final)
    try:
        with open(transcript_path, "rb") as fh:
            if byte_offset > 0:
                fh.seek(byte_offset)
            while True:
                raw_line = fh.readline()
                if not raw_line or not raw_line.endswith(b"\n"):
                    break
                end_off = fh.tell()
                line_txt = raw_line.decode("utf-8", errors="replace")
                for ev in parse_transcript_line(provider, line_txt):
                    if ev.kind in ("user", "assistant") and ev.text.strip():
                        records.append((ev.kind, ev.text.strip(), end_off, bool(ev.is_final)))
    except OSError:
        return []

    turns: list[CompletedTurn] = []
    cur_user: str | None = None
    cur_final_assistant: str | None = None
    cur_any_assistant: str | None = None
    cur_end_offset: int = byte_offset

    for kind, text, end_off, is_final in records:
        if kind == "user":
            if cur_user is not None:
                best_asst = cur_final_assistant or cur_any_assistant
                if best_asst is not None:
                    turns.append(CompletedTurn(cur_user, best_asst, cur_end_offset))
            cur_user = text
            cur_final_assistant = None
            cur_any_assistant = None
            cur_end_offset = end_off
        elif kind == "assistant":
            if cur_user is not None:
                cur_any_assistant = text
                if is_final:
                    cur_final_assistant = text
                cur_end_offset = end_off

    # For the trailing turn, ONLY emit when a true final reply (no pending tool_calls) exists!
    if include_final_turn and cur_user is not None and cur_final_assistant is not None:
        turns.append(CompletedTurn(cur_user, cur_final_assistant, cur_end_offset))

    return turns


def _find_t3_bin() -> str | None:
    merged = build_merged_path()
    for d in merged.split(os.pathsep):
        cand = os.path.join(d, "t3")
        if os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return None


def dispatch_t3_mirror_turn(thread_id: str, user_text: str, timeout: float = 25.0) -> bool:
    """Send `user_text` to an existing T3 thread via `t3 thread send --wait <thread> -`."""
    t3_bin = _find_t3_bin()
    if not t3_bin or not thread_id or not user_text.strip():
        return False
    env = dict(os.environ)
    env["PATH"] = build_merged_path()
    try:
        proc = subprocess.run(
            [t3_bin, "thread", "send", "--wait", thread_id, "-"],
            input=user_text,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
        )
        return proc.returncode == 0
    except Exception:
        return False


class PcToT3MirrorWatcher:
    """Background daemon that mirrors completed PC Herdr turns into T3 mobile automatically."""

    def __init__(
        self,
        *,
        registry: BindingRegistry | None = None,
        mirror_store: MirrorStateStore | None = None,
        core: CoreClient | None = None,
        poll_interval: float = 1.5,
        quiet_settle_sec: float = 1.2,
    ) -> None:
        self.registry = registry or BindingRegistry()
        self.mirror_store = mirror_store or MirrorStateStore()
        self.core = core or CoreClient(timeout=6.0, allow_autostart=False)
        self.poll_interval = poll_interval
        self.quiet_settle_sec = quiet_settle_sec
        self._stop_ev = threading.Event()

    def stop(self) -> None:
        self._stop_ev.set()

    def _is_terminal_settled(self, binding: SessionBinding, tpath: str) -> bool:
        try:
            age = time.time() - os.path.getmtime(tpath)
        except OSError:
            return False
        if age < self.quiet_settle_sec:
            return False
        if not binding.terminal_address:
            return True
        try:
            term = self.core.terminal_get(binding.terminal_address)
        except CoreError:
            return True
        if not term or term.get("state") != "live":
            return True
        st = term.get("status")
        if isinstance(st, dict):
            state = str(st.get("state") or "").lower()
            if state in ("working", "blocked"):
                return False
        return True

    def _resolve_transcript(self, binding: SessionBinding) -> tuple[SessionBinding, str | None]:
        tpath = binding.transcript_path
        if tpath and os.path.isfile(tpath):
            return binding, tpath
        if binding.terminal_address:
            try:
                term = self.core.terminal_get(binding.terminal_address)
                if term and term.get("state") == "live":
                    resolved = resolve_live_session(term)
                    if resolved.transcript_path and os.path.isfile(resolved.transcript_path):
                        binding = self.registry.update(
                            binding.binding_id,
                            native_session_id=resolved.native_session_id or binding.native_session_id,
                            transcript_path=resolved.transcript_path,
                        ) or binding
                        return binding, resolved.transcript_path
            except CoreError:
                pass
        if binding.native_session_id:
            found = find_transcript_by_id(binding.provider, binding.native_session_id, binding.cwd)
            if found and os.path.isfile(found):
                return binding, found
        return binding, None

    def _reconcile_live_terminal(
        self,
        binding: SessionBinding,
        live_terms_cache: list[dict[str, Any]] | None,
    ) -> tuple[SessionBinding, list[dict[str, Any]] | None]:
        """Auto-rebind & re-label when a previously synced native_session_id reappears on a new terminal."""
        if not binding.native_session_id or not binding.t3_thread_id:
            return binding, live_terms_cache

        try:
            cur_term = self.core.terminal_get(binding.terminal_address) if binding.terminal_address else None
        except CoreError:
            return binding, live_terms_cache

        is_same_live = (
            cur_term is not None
            and cur_term.get("state") == "live"
            and (not binding.created_ms or int(cur_term.get("created_ms") or 0) == binding.created_ms)
        )
        if is_same_live and cur_term is not None:
            labels = cur_term.get("labels") if isinstance(cur_term.get("labels"), dict) else {}
            if labels.get("herdr.t3.synced") != "1":
                try:
                    self.core.terminal_label(
                        binding.terminal_address,
                        {
                            "herdr.t3.synced": "1",
                            "herdr.t3.binding": binding.binding_id,
                            "herdr.t3.thread": binding.t3_thread_id,
                        },
                    )
                except CoreError:
                    pass
            return binding, live_terms_cache

        # Bound terminal is dead -> check if another live terminal is already running the same native_session_id
        if live_terms_cache is None:
            try:
                live_terms_cache = self.core.terminal_list(all_terminals=False)
            except CoreError:
                return binding, live_terms_cache

        target_sid = binding.native_session_id.strip().lower()
        for t in live_terms_cache:
            if t.get("state") != "live":
                continue
            addr = str(t.get("address") or "")
            if not addr:
                continue
            resolved = resolve_live_session(t)
            if not resolved.native_session_id or resolved.native_session_id.strip().lower() != target_sid:
                continue
            if binding.provider and resolved.provider != "shell" and resolved.provider != binding.provider:
                continue
            labels = t.get("labels") if isinstance(t.get("labels"), dict) else {}
            binding = self.registry.update(
                binding.binding_id,
                terminal_address=addr,
                created_ms=int(t.get("created_ms") or 0),
                transcript_path=resolved.transcript_path or binding.transcript_path,
                space_id=str(labels.get("herdr.space") or "").split("/")[-1] or binding.space_id,
                tab_id=str(labels.get("herdr.tab") or "").split("/")[-1] or binding.tab_id,
            ) or binding
            try:
                self.core.terminal_label(
                    addr,
                    {
                        "herdr.t3.synced": "1",
                        "herdr.t3.binding": binding.binding_id,
                        "herdr.t3.thread": binding.t3_thread_id,
                    },
                )
            except CoreError:
                pass
            break
        return binding, live_terms_cache

    def poll_once(self) -> int:
        """Scan synced bindings once and mirror any newly completed PC turns. Returns mirrored count."""
        mirrored = 0
        live_terms_cache: list[dict[str, Any]] | None = None
        for binding in self.registry.list_all():
            if not binding.synced or not binding.t3_thread_id:
                continue
            if binding.provider not in ("codex", "claude", "antigravity"):
                continue

            binding, live_terms_cache = self._reconcile_live_terminal(binding, live_terms_cache)

            if self.mirror_store.is_phone_turn_active(binding.binding_id):
                continue

            binding, tpath = self._resolve_transcript(binding)
            if not tpath:
                continue

            try:
                fsize = os.path.getsize(tpath)
            except OSError:
                continue

            # If this binding has never been watermarked for this transcript yet,
            # watermark at current EOF so we only mirror future PC turns without flooding old history.
            if binding.last_synced_transcript != tpath or binding.last_synced_offset <= 0:
                self.registry.update(
                    binding.binding_id,
                    last_synced_offset=fsize,
                    last_synced_transcript=tpath,
                )
                continue

            if fsize <= binding.last_synced_offset:
                continue

            settled = self._is_terminal_settled(binding, tpath)
            turns = extract_completed_pc_turns(
                binding.provider,
                tpath,
                byte_offset=binding.last_synced_offset,
                include_final_turn=settled,
            )
            if not turns:
                continue

            # Re-check phone turn lock right before dispatching
            if self.mirror_store.is_phone_turn_active(binding.binding_id):
                continue

            # Mirror at most 4 turns per poll tick to keep thread updates snappy
            for turn in turns[:4]:
                # Bound very long user/assistant texts slightly for T3 delivery stability
                u_txt = turn.user_text
                a_txt = turn.assistant_text
                if len(u_txt) > 8000:
                    u_txt = u_txt[:7999] + "…"
                if len(a_txt) > 24000:
                    a_txt = a_txt[:23999] + "…"

                ticket_id = self.mirror_store.enqueue_ticket(
                    binding_id=binding.binding_id,
                    user_text=u_txt,
                    assistant_text=a_txt,
                    end_offset=turn.end_offset,
                    transcript_path=tpath,
                )
                ok = dispatch_t3_mirror_turn(binding.t3_thread_id, u_txt)
                if ok:
                    self.registry.update(
                        binding.binding_id,
                        last_synced_offset=turn.end_offset,
                        last_synced_transcript=tpath,
                    )
                    mirrored += 1
                else:
                    self.mirror_store.remove_ticket(ticket_id)
                    break

        return mirrored

    def run_forever(self) -> None:
        while not self._stop_ev.is_set():
            try:
                self.poll_once()
            except Exception:
                pass
            self._stop_ev.wait(self.poll_interval)
