"""Atomic persistent registry mapping Herdr terminals to T3 threads and native sessions."""

from __future__ import annotations

import fcntl
import json
import os
import tempfile
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any

from .config import DEFAULT_BINDINGS_FILE


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass
class SessionBinding:
    binding_id: str
    terminal_address: str
    created_ms: int
    core_id: str
    provider: str               # "codex" | "claude" | "antigravity" | "shell"
    native_session_id: str | None
    transcript_path: str | None
    cwd: str
    project_name: str
    title: str
    space_id: str | None
    tab_id: str | None
    t3_project_id: str | None = None
    t3_thread_id: str | None = None
    synced: bool = True
    updated_at: str = ""
    last_synced_offset: int = 0
    last_synced_transcript: str | None = None

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        if not d.get("updated_at"):
            d["updated_at"] = utc_now_iso()
        return d

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> SessionBinding:
        return cls(
            binding_id=str(raw.get("binding_id") or ""),
            terminal_address=str(raw.get("terminal_address") or ""),
            created_ms=int(raw.get("created_ms") or 0),
            core_id=str(raw.get("core_id") or ""),
            provider=str(raw.get("provider") or "shell"),
            native_session_id=raw.get("native_session_id") or None,
            transcript_path=raw.get("transcript_path") or None,
            cwd=str(raw.get("cwd") or ""),
            project_name=str(raw.get("project_name") or ""),
            title=str(raw.get("title") or ""),
            space_id=raw.get("space_id") or None,
            tab_id=raw.get("tab_id") or None,
            t3_project_id=raw.get("t3_project_id") or None,
            t3_thread_id=raw.get("t3_thread_id") or None,
            synced=bool(raw.get("synced", True)),
            updated_at=str(raw.get("updated_at") or utc_now_iso()),
            last_synced_offset=max(0, int(raw.get("last_synced_offset") or 0)),
            last_synced_transcript=raw.get("last_synced_transcript") or None,
        )


def make_binding_id(core_id: str, address: str, created_ms: int) -> str:
    short_core = (core_id or "local")[:8]
    return f"herdr-{short_core}-{address}-{created_ms}"


class BindingRegistry:
    """File-locked atomic JSON registry shared between `herdr-t3-sync` and `herdr-acp`."""

    def __init__(self, path: str = DEFAULT_BINDINGS_FILE) -> None:
        self.path = os.path.expanduser(path)
        self.lock_path = self.path + ".lock"

    def _ensure_dir(self) -> None:
        parent = os.path.dirname(self.path)
        if parent:
            os.makedirs(parent, exist_ok=True)

    def _read_unlocked(self) -> dict[str, SessionBinding]:
        if not os.path.isfile(self.path):
            return {}
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, json.JSONDecodeError):
            return {}
        sessions = data.get("sessions") if isinstance(data, dict) else None
        if not isinstance(sessions, dict):
            return {}
        out: dict[str, SessionBinding] = {}
        for bid, raw in sessions.items():
            if isinstance(raw, dict):
                b = SessionBinding.from_dict(raw)
                if b.binding_id:
                    out[b.binding_id] = b
        return out

    def _write_unlocked(self, items: dict[str, SessionBinding]) -> None:
        self._ensure_dir()
        payload = {
            "version": 1,
            "updated_at": utc_now_iso(),
            "sessions": {k: v.to_dict() for k, v in items.items()},
        }
        parent = os.path.dirname(self.path) or "."
        fd, tmp_path = tempfile.mkstemp(prefix=".bindings-", dir=parent, text=True)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False, indent=2)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, self.path)
        except Exception:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise

    def list_all(self) -> list[SessionBinding]:
        return list(self._read_unlocked().values())

    def get(self, binding_id: str) -> SessionBinding | None:
        return self._read_unlocked().get(binding_id)

    def find_by_terminal(self, address: str, created_ms: int | None = None) -> SessionBinding | None:
        items = self._read_unlocked().values()
        best: SessionBinding | None = None
        for b in items:
            if b.terminal_address != address:
                continue
            if created_ms is not None and b.created_ms == created_ms:
                return b
            if best is None or b.updated_at > best.updated_at:
                best = b
        return best

    def find_by_native_session(
        self,
        native_session_id: str | None,
        *,
        provider: str | None = None,
        synced_only: bool = True,
    ) -> SessionBinding | None:
        sid = (native_session_id or "").strip().lower()
        if not sid:
            return None
        best: SessionBinding | None = None
        for b in self._read_unlocked().values():
            if not b.native_session_id or b.native_session_id.strip().lower() != sid:
                continue
            if provider and b.provider and b.provider != provider:
                continue
            if synced_only and not (b.synced and b.t3_thread_id):
                continue
            if best is None or b.updated_at > best.updated_at:
                best = b
        return best

    def upsert(self, binding: SessionBinding) -> SessionBinding:
        self._ensure_dir()
        with open(self.lock_path, "a+", encoding="utf-8") as lock_fh:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
            try:
                items = self._read_unlocked()
                binding.updated_at = utc_now_iso()
                items[binding.binding_id] = binding
                self._write_unlocked(items)
                return binding
            finally:
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)

    def update(self, binding_id: str, **patch: Any) -> SessionBinding | None:
        self._ensure_dir()
        with open(self.lock_path, "a+", encoding="utf-8") as lock_fh:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
            try:
                items = self._read_unlocked()
                existing = items.get(binding_id)
                if existing is None:
                    return None
                for k, v in patch.items():
                    if hasattr(existing, k):
                        setattr(existing, k, v)
                existing.updated_at = utc_now_iso()
                items[binding_id] = existing
                self._write_unlocked(items)
                return existing
            finally:
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)

    def remove(self, binding_id: str) -> bool:
        self._ensure_dir()
        with open(self.lock_path, "a+", encoding="utf-8") as lock_fh:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
            try:
                items = self._read_unlocked()
                if binding_id not in items:
                    return False
                del items[binding_id]
                self._write_unlocked(items)
                return True
            finally:
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
