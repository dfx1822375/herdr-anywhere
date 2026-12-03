"""Standard ACP v1 JSON-RPC stdio server (`herdr-acp`) bridging T3 Code to Herdr Core."""

from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
import uuid
from typing import Any

from . import __version__
from .agy_quota import agy_snapshot_to_provider_quotas, get_agy_quota, read_cached_agy_quota
from .catalog import directory_key, load_catalog
from .config import (
    AGENTS,
    AGENTS_BY_KEY,
    AGENTS_BY_MODEL,
    DEFAULT_MACHINE,
    build_agent_start_argv,
    build_merged_path,
    discover_shared_json_path,
)
from .core_client import CoreClient, CoreError, extract_tab_terminals, strip_machine_prefix
from .mirror_sync import MirrorStateStore
from .registry import BindingRegistry, SessionBinding, make_binding_id, utc_now_iso
from .session_resolver import (
    DiskHistorySession,
    ProviderQuota,
    SessionUsage,
    TranscriptEvent,
    compute_session_usage,
    detect_provider_from_terminal,
    extract_first_user_title,
    find_transcript_by_id,
    format_quota_reset,
    format_token_count,
    list_disk_history_sessions,
    merge_provider_quotas,
    parse_t3_config_quotas,
    read_codex_rate_limits,
    read_conversation_turns,
    read_transcript_events,
    resolve_live_session,
    screen_diff_text,
    strip_ansi,
)
from .t3_rpc import T3Client, T3RpcError


SLASH_COMMANDS: list[dict[str, Any]] = [
    {"name": "resume", "description": "列出同目录所有在线和历史会话，并直接上下选择切换", "input": {"hint": "留空弹出选择列表，或直接输入编号/关键词"}},
    {"name": "sync", "description": "同步电脑端最新对话记录到当前手机线程", "input": {"hint": "留空增量同步，或填数字如 10 回看最近 10 条"}},
    {"name": "new", "description": "在当前目录新建 Herdr 会话并切换", "input": {"hint": "codex | claude | agy"}},
    {"name": "status", "description": "查看当前终端状态、5h/周额度与会话 Token 用量"},
]

_PROVIDER_LABELS = {
    "codex": "Codex",
    "claude": "Claude Code",
    "antigravity": "Antigravity",
    "shell": "终端",
}

_STATUS_LABELS = {
    "working": "运行中",
    "blocked": "待确认",
    "idle": "空闲",
    "done": "已完成",
    "error": "异常",
}

_GENERIC_TITLES = frozenset({
    "codex", "claude", "claude code", "antigravity", "agy", "shell", "bash", "zsh", "sh", "终端",
})


_USER_REQUEST_RE = re.compile(r"<user_request>\s*(.*?)\s*</user_request>", re.S | re.I)
_T3_WRAPPER_TAGS_RE = re.compile(
    r"<(?:t3_code_instructions|runtime_info|pull_request_linking|system_reminder)>.*?"
    r"</(?:t3_code_instructions|runtime_info|pull_request_linking|system_reminder)>",
    re.S | re.I,
)
_T3_TOOL_PREFIX_RE = re.compile(
    r"^\[T3 Code:[^\]]*\]\s*",
    re.I,
)


def extract_clean_user_prompt(prompt_blocks: Any) -> str:
    """Extract only the real user message from T3's ACP prompt content blocks."""
    texts: list[str] = []
    if isinstance(prompt_blocks, list):
        for block in prompt_blocks:
            if isinstance(block, dict) and isinstance(block.get("text"), str):
                texts.append(block["text"])
            elif isinstance(block, str):
                texts.append(block)
    elif isinstance(prompt_blocks, str):
        texts.append(prompt_blocks)

    combined = "\n".join(texts).strip()
    if not combined:
        return ""

    m = _USER_REQUEST_RE.search(combined)
    if m:
        extracted = m.group(1).strip()
    else:
        extracted = _T3_WRAPPER_TAGS_RE.sub("", combined).strip()

    extracted = _T3_TOOL_PREFIX_RE.sub("", extracted).strip()
    return extracted


def _model_catalog(current_model_id: str = "herdr-codex") -> dict[str, Any]:
    return {
        "currentModelId": current_model_id,
        "availableModels": [
            {"modelId": spec.model_id, "name": f"{spec.name} (Herdr)"}
            for spec in AGENTS
        ],
    }


def _tool_kind(name: str | None) -> str:
    low = (name or "").lower()
    if any(k in low for k in ("read", "view", "cat", "list", "outline")):
        return "read"
    if any(k in low for k in ("edit", "write", "patch", "apply", "replace")):
        return "edit"
    if any(k in low for k in ("search", "grep", "find", "glob")):
        return "search"
    return "execute"


class HerdrAcpServer:
    """Bidirectional ACP v1 stdio server bridging T3 threads directly to Herdr Core terminals."""

    def __init__(
        self,
        *,
        core: CoreClient | None = None,
        registry: BindingRegistry | None = None,
        mirror_store: MirrorStateStore | None = None,
        stdin: Any = None,
        stdout: Any = None,
    ) -> None:
        self.core = core or CoreClient(timeout=12.0, allow_autostart=False)
        self.registry = registry or BindingRegistry()
        self.mirror_store = mirror_store or MirrorStateStore()
        self.stdin = stdin if stdin is not None else sys.stdin
        self.stdout = stdout if stdout is not None else sys.stdout

        self._write_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._agent_req_seq = 1000
        self._pending_client_replies: dict[int, tuple[threading.Event, list[Any]]] = {}
        self._cancel_events: dict[str, threading.Event] = {}
        self._lazy_sessions: dict[str, dict[str, Any]] = {}
        self._session_models: dict[str, str] = {}
        self._last_candidates: dict[str, list[dict[str, Any]]] = {}
        self._supports_form_elicitation: bool = True
        self._active_workers: list[threading.Thread] = []

    def _send(self, payload: dict[str, Any]) -> None:
        line = json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
        with self._write_lock:
            self.stdout.write(line)
            self.stdout.flush()

    def _send_result(self, req_id: Any, result: dict[str, Any]) -> None:
        self._send({"jsonrpc": "2.0", "id": req_id, "result": result})

    def _send_error(self, req_id: Any, code: int, message: str) -> None:
        self._send({"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}})

    def _send_update(self, session_id: str, update: dict[str, Any]) -> None:
        self._send({
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {"sessionId": session_id, "update": update},
        })

    def _emit_text(self, session_id: str, text: str, *, role: str = "assistant") -> None:
        if not text:
            return
        kind = "user_message_chunk" if role == "user" else "agent_message_chunk"
        self._send_update(session_id, {"sessionUpdate": kind, "content": {"type": "text", "text": text}})

    def _emit_thought(self, session_id: str, text: str) -> None:
        if not text:
            return
        self._send_update(session_id, {"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": text}})

    def _emit_transcript_event(self, session_id: str, ev: TranscriptEvent, emitted_tools: set[str]) -> bool:
        """Emit one parsed TranscriptEvent as native ACP update. Returns True if assistant content emitted."""
        if ev.kind == "assistant":
            self._emit_text(session_id, ev.text + "\n", role="assistant")
            return True
        if ev.kind == "thought":
            self._emit_thought(session_id, ev.text + "\n")
            return False
        if ev.kind == "tool_call":
            tid = ev.tool_id or f"tc-{uuid.uuid4().hex[:8]}"
            emitted_tools.add(tid)
            update: dict[str, Any] = {
                "sessionUpdate": "tool_call",
                "toolCallId": tid,
                "title": ev.tool_name or "tool",
                "kind": _tool_kind(ev.tool_name),
                "status": ev.tool_status or "in_progress",
            }
            if ev.tool_input:
                update["rawInput"] = {"input": ev.tool_input}
            self._send_update(session_id, update)
            return False
        if ev.kind == "tool_update":
            tid = ev.tool_id or f"tc-{uuid.uuid4().hex[:8]}"
            if tid not in emitted_tools:
                emitted_tools.add(tid)
                self._send_update(
                    session_id,
                    {
                        "sessionUpdate": "tool_call",
                        "toolCallId": tid,
                        "title": "tool",
                        "kind": "execute",
                        "status": "in_progress",
                    },
                )
            upd: dict[str, Any] = {
                "sessionUpdate": "tool_call_update",
                "toolCallId": tid,
                "status": ev.tool_status or "completed",
            }
            if ev.text:
                upd["content"] = [{"type": "content", "content": {"type": "text", "text": ev.text}}]
            self._send_update(session_id, upd)
            return False
        return False

    def _request_permission_from_client(
        self,
        session_id: str,
        prompt_excerpt: str,
        cancel_ev: threading.Event,
    ) -> str | None:
        """Send ACP `session/request_permission` and wait for the user's button tap in T3."""
        with self._state_lock:
            self._agent_req_seq += 1
            req_id = self._agent_req_seq
            done_ev = threading.Event()
            box: list[Any] = []
            self._pending_client_replies[req_id] = (done_ev, box)

        tool_call_id = f"herdr-perm-{req_id}"
        title = "Herdr 终端等待确认"
        self._send({
            "jsonrpc": "2.0",
            "id": req_id,
            "method": "session/request_permission",
            "params": {
                "sessionId": session_id,
                "toolCall": {
                    "toolCallId": tool_call_id,
                    "title": title,
                    "kind": "execute",
                    "status": "pending",
                    "rawInput": {"terminalPrompt": prompt_excerpt[-1200:]},
                    "content": [{"type": "content", "content": {"type": "text", "text": prompt_excerpt[-1200:]}}],
                },
                "options": [
                    {"optionId": "allow_once", "name": "确认 / 允许 (Enter)", "kind": "allow_once"},
                    {"optionId": "allow_always", "name": "第二项 / 始终允许 (↓+Enter)", "kind": "allow_always"},
                    {"optionId": "reject_once", "name": "拒绝 / 取消 (Esc)", "kind": "reject_once"},
                ],
            },
        })

        try:
            while not done_ev.is_set() and not cancel_ev.is_set():
                done_ev.wait(timeout=0.25)
            if cancel_ev.is_set() or not box:
                return None
            reply = box[0]
            result = reply.get("result") if isinstance(reply, dict) else None
            outcome = result.get("outcome") if isinstance(result, dict) else None
            if isinstance(outcome, dict) and outcome.get("outcome") == "selected":
                opt = outcome.get("optionId")
                return str(opt) if opt else None
            return None
        finally:
            with self._state_lock:
                self._pending_client_replies.pop(req_id, None)

    def _apply_permission_choice(self, address: str, option_id: str | None) -> None:
        if not option_id:
            return
        if option_id == "allow_once":
            self.core.terminal_keys(address, ["enter"])
        elif option_id == "allow_always":
            self.core.terminal_keys(address, ["down", "enter"])
        elif option_id == "reject_once":
            self.core.terminal_keys(address, ["esc"])

    def _resolve_space_for_folder(self, cwd: str) -> str:
        try:
            doc_val, _ = self.core.doc_get("herdr-app")
            target_key = directory_key(DEFAULT_MACHINE, cwd)
            for sp in (doc_val or {}).get("spaces", []):
                if isinstance(sp, dict) and directory_key(DEFAULT_MACHINE, sp.get("folder")) == target_key:
                    sid = strip_machine_prefix(str(sp.get("id") or ""), DEFAULT_MACHINE)
                    if sid:
                        return sid
        except CoreError:
            pass
        return f"sp{uuid.uuid4().hex}"

    def _spawn_or_resume_terminal(self, binding: SessionBinding) -> SessionBinding:
        """Start or auto-resume the bound Herdr Core terminal and update registry."""
        folder = binding.cwd if (binding.cwd and os.path.isdir(binding.cwd)) else os.path.expanduser("~")
        space_id = strip_machine_prefix(binding.space_id, DEFAULT_MACHINE) or self._resolve_space_for_folder(folder)
        tab_id = f"tb{uuid.uuid4().hex}"
        spec = AGENTS_BY_KEY.get(binding.provider)
        agent_name = spec.name if spec else "Shell"
        argv = build_agent_start_argv(binding.provider, binding.native_session_id, use_login_shell_wrapper=True)
        labels = {
            "herdr.space": space_id,
            "herdr.tab": tab_id,
            "where": f"{binding.project_name or os.path.basename(folder.rstrip('/')) or 'Herdr'} / {agent_name}",
            "herdr.t3.binding": binding.binding_id,
            "herdr.t3.synced": "1",
        }
        term = self.core.terminal_run(
            cwd=folder,
            argv=argv,
            labels=labels,
            env={"PATH": build_merged_path()},
            keep=True,
            no_parent=True,
            timeout=15.0,
        )
        new_addr = str(term.get("address") or "")
        new_created = int(term.get("created_ms") or 0)

        # Wait briefly for the resumed/started agent CLI to reach an interactive ready state
        deadline = time.monotonic() + 7.0
        while time.monotonic() < deadline:
            time.sleep(0.35)
            fresh = self.core.terminal_get(new_addr)
            if not fresh or fresh.get("state") != "live":
                break
            st = fresh.get("status")
            if isinstance(st, dict) and st.get("state") in ("idle", "done", "blocked"):
                break
            if binding.provider == "shell":
                break

        fresh = self.core.terminal_get(new_addr) or term
        resolved = resolve_live_session(fresh)
        updated = self.registry.update(
            binding.binding_id,
            terminal_address=new_addr,
            created_ms=new_created,
            space_id=space_id,
            tab_id=tab_id,
            native_session_id=resolved.native_session_id or binding.native_session_id,
            transcript_path=resolved.transcript_path or binding.transcript_path,
            synced=True,
        )
        return updated or binding

    def _ensure_live_binding(self, session_id: str) -> tuple[SessionBinding, dict[str, Any], bool]:
        """Return `(binding, live_term, was_resumed)` for `session_id`."""
        binding = self.registry.get(session_id)
        if binding is None:
            # Lazily materialize a session created via T3's `session/new`
            with self._state_lock:
                lazy = self._lazy_sessions.pop(session_id, None)
            if lazy is None:
                raise CoreError(f"未找到 Herdr 会话绑定: {session_id}")
            model_id = self._session_models.get(session_id, lazy.get("model_id", "herdr-codex"))
            spec = AGENTS_BY_MODEL.get(model_id) or AGENTS[0]
            cwd = lazy.get("cwd") or os.path.expanduser("~")
            catalog = load_catalog(discover_shared_json_path())
            proj = catalog.find_project_by_folder(cwd, DEFAULT_MACHINE) if catalog else None
            hello = self.core.hello()
            core_id = str((hello.get("core") or {}).get("id") or "local")
            binding = SessionBinding(
                binding_id=session_id,
                terminal_address="",
                created_ms=0,
                core_id=core_id,
                provider=spec.key,
                native_session_id=None,
                transcript_path=None,
                cwd=cwd,
                project_name=proj.name if proj else (os.path.basename(cwd.rstrip("/")) or "Herdr"),
                title=f"{spec.name} (Herdr)",
                space_id=self._resolve_space_for_folder(cwd),
                tab_id=None,
                synced=True,
            )
            self.registry.upsert(binding)
            binding = self._spawn_or_resume_terminal(binding)
            term = self.core.terminal_get(binding.terminal_address)
            if not term:
                raise CoreError("新建 Herdr 终端启动失败。")
            return binding, term, True

        # Check whether the bound terminal is still live and matches identity
        term = self.core.terminal_get(binding.terminal_address) if binding.terminal_address else None
        is_same_live = (
            term is not None
            and term.get("state") == "live"
            and (not binding.created_ms or int(term.get("created_ms") or 0) == binding.created_ms)
        )
        if is_same_live and term is not None:
            # Refresh native session / transcript if previously missing
            if not binding.transcript_path or not os.path.isfile(binding.transcript_path):
                resolved = resolve_live_session(term)
                if resolved.native_session_id or resolved.transcript_path:
                    binding = self.registry.update(
                        binding.binding_id,
                        provider=resolved.provider if resolved.provider != "shell" else binding.provider,
                        native_session_id=resolved.native_session_id or binding.native_session_id,
                        transcript_path=resolved.transcript_path or binding.transcript_path,
                    ) or binding
            return binding, term, False

        # Before auto-spawning a new resume terminal, check if another live Herdr terminal
        # is already running the same native_session_id (e.g. reopened in Herdr Desktop after reboot).
        if binding.native_session_id:
            target_sid = binding.native_session_id.strip().lower()
            try:
                for cand in self.core.terminal_list(all_terminals=False):
                    if cand.get("state") != "live":
                        continue
                    c_addr = str(cand.get("address") or "")
                    if not c_addr:
                        continue
                    c_res = resolve_live_session(cand)
                    if not c_res.native_session_id or c_res.native_session_id.strip().lower() != target_sid:
                        continue
                    if binding.provider and c_res.provider != "shell" and c_res.provider != binding.provider:
                        continue
                    c_labels = cand.get("labels") if isinstance(cand.get("labels"), dict) else {}
                    binding = self.registry.update(
                        binding.binding_id,
                        terminal_address=c_addr,
                        created_ms=int(cand.get("created_ms") or 0),
                        transcript_path=c_res.transcript_path or binding.transcript_path,
                        space_id=strip_machine_prefix(c_labels.get("herdr.space"), DEFAULT_MACHINE) or binding.space_id,
                        tab_id=strip_machine_prefix(c_labels.get("herdr.tab"), DEFAULT_MACHINE) or binding.tab_id,
                    ) or binding
                    try:
                        self.core.terminal_label(
                            c_addr,
                            {
                                "herdr.t3.synced": "1",
                                "herdr.t3.binding": binding.binding_id,
                                "herdr.t3.thread": binding.t3_thread_id or "",
                            },
                        )
                    except CoreError:
                        pass
                    return binding, cand, False
            except CoreError:
                pass

        # Original Herdr terminal exited or disappeared -> auto-resume!
        if binding.native_session_id:
            self._emit_text(
                session_id,
                f"> 原 Herdr 终端 ({binding.terminal_address}) 已退出，正在原目录自动拉起续聊…\n\n",
            )
        else:
            self._emit_text(
                session_id,
                f"> 原 Herdr 终端 ({binding.terminal_address}) 已退出，正在原目录重新启动 {binding.provider}…\n\n",
            )
        binding = self._spawn_or_resume_terminal(binding)
        new_term = self.core.terminal_get(binding.terminal_address)
        if not new_term or new_term.get("state") != "live":
            raise CoreError("自动拉起 Herdr 终端失败，请检查项目目录与 CLI 环境。")
        return binding, new_term, True

    def _handle_initialize(self, req_id: Any, params: dict[str, Any]) -> None:
        caps = params.get("capabilities") if isinstance(params.get("capabilities"), dict) else {}
        client_caps = params.get("clientCapabilities") if isinstance(params.get("clientCapabilities"), dict) else {}
        elic = caps.get("elicitation") or client_caps.get("elicitation")
        if isinstance(elic, dict):
            self._supports_form_elicitation = "form" in elic
        self._send_result(
            req_id,
            {
                "protocolVersion": 1,
                "agentCapabilities": {
                    "loadSession": True,
                    "sessionCapabilities": {
                        "list": {},
                        "resume": {},
                        "delete": {},
                    },
                },
                "agentInfo": {
                    "name": "herdr-acp",
                    "title": "Herdr",
                    "version": __version__,
                },
                "authMethods": [],
            },
        )

    def _handle_session_list(self, req_id: Any, params: dict[str, Any]) -> None:
        req_cwd = str(params.get("cwd") or "").strip()
        req_key = directory_key(DEFAULT_MACHINE, req_cwd) if req_cwd else ""

        sessions_out: list[dict[str, Any]] = []
        seen_ids: set[str] = set()

        # 1. Bound sessions from registry (live OR resumable exited sessions)
        for b in self.registry.list_all():
            if not b.synced:
                continue
            if req_key and b.cwd and directory_key(DEFAULT_MACHINE, b.cwd) != req_key:
                continue
            seen_ids.add(b.binding_id)
            sessions_out.append({
                "sessionId": b.binding_id,
                "cwd": b.cwd or req_cwd or os.path.expanduser("~"),
                "title": b.title or f"{b.project_name} · {b.terminal_address}",
                "updatedAt": b.updated_at or utc_now_iso(),
            })

        # 2. Live Herdr Core terminals matching cwd not yet bound
        try:
            hello = self.core.hello()
            core_id = str((hello.get("core") or {}).get("id") or "local")
            for term in self.core.terminal_list(all_terminals=False):
                if term.get("state") != "live":
                    continue
                tcwd = str(term.get("cwd") or "")
                if req_key and directory_key(DEFAULT_MACHINE, tcwd) != req_key:
                    continue
                addr = str(term.get("address") or "")
                created = int(term.get("created_ms") or 0)
                bid = make_binding_id(core_id, addr, created)
                if bid in seen_ids:
                    continue
                seen_ids.add(bid)
                title = str(term.get("title") or "").strip() or str((term.get("labels") or {}).get("where") or addr)
                sessions_out.append({
                    "sessionId": bid,
                    "cwd": tcwd or req_cwd,
                    "title": title,
                    "updatedAt": utc_now_iso(),
                })
        except CoreError:
            pass

        # 3. Recent disk history sessions for this project directory
        if req_cwd:
            for hist in list_disk_history_sessions(req_cwd, limit=12):
                h_bid = f"herdr-hist-{hist.provider}-{hist.native_session_id[:16]}"
                if h_bid in seen_ids:
                    continue
                seen_ids.add(h_bid)
                sessions_out.append({
                    "sessionId": h_bid,
                    "cwd": hist.cwd or req_cwd,
                    "title": f"[历史·{_PROVIDER_LABELS.get(hist.provider, hist.provider)}] {hist.title}",
                    "updatedAt": hist.updated_at,
                })

        self._send_result(req_id, {"sessions": sessions_out})

    def _handle_session_new(self, req_id: Any, params: dict[str, Any]) -> None:
        cwd = str(params.get("cwd") or os.path.expanduser("~"))
        sid = f"herdr-new-{uuid.uuid4().hex[:12]}"
        with self._state_lock:
            self._lazy_sessions[sid] = {"cwd": cwd, "model_id": "herdr-codex"}
            self._session_models[sid] = "herdr-codex"
        self._send_result(req_id, {"sessionId": sid, "models": _model_catalog("herdr-codex")})
        self._send_update(sid, {"sessionUpdate": "available_commands_update", "availableCommands": SLASH_COMMANDS})

    def _handle_session_resume_or_load(self, req_id: Any, params: dict[str, Any], *, is_load: bool) -> None:
        sid = str(params.get("sessionId") or "")
        binding = self.registry.get(sid)
        should_replay = is_load or bool(params.get("replayFrom"))

        model_id = "herdr-codex"
        if binding is not None:
            spec = AGENTS_BY_KEY.get(binding.provider)
            if spec:
                model_id = spec.model_id
            with self._state_lock:
                self._session_models[sid] = model_id

            if should_replay:
                tpath = binding.transcript_path
                if (not tpath or not os.path.isfile(tpath)) and binding.native_session_id:
                    tpath = find_transcript_by_id(binding.provider, binding.native_session_id, binding.cwd)
                turns, end_offset = read_conversation_turns(binding.provider, tpath, byte_offset=0, max_messages=24)
                replayed_any = False
                for ev in turns:
                    if ev.kind == "user":
                        self._emit_text(sid, ev.text, role="user")
                        replayed_any = True
                    elif ev.kind == "assistant":
                        self._emit_text(sid, ev.text, role="assistant")
                        replayed_any = True
                if tpath and end_offset > 0:
                    self.registry.update(
                        binding.binding_id,
                        last_synced_offset=end_offset,
                        last_synced_transcript=tpath,
                    )
                if not replayed_any:
                    status_desc = (
                        f"已接入 Herdr 会话 **{binding.title or binding.project_name}**。\n\n"
                        f"可直接打字回复，或发送 `/resume` 切换同目录会话、`/sync` 同步电脑端新记录、`/status` 查看状态与额度。"
                    )
                    self._emit_text(sid, status_desc, role="assistant")

        self._send_result(req_id, {"models": _model_catalog(model_id)})
        if sid:
            self._send_update(sid, {"sessionUpdate": "available_commands_update", "availableCommands": SLASH_COMMANDS})

    def _handle_session_set_model(self, req_id: Any, params: dict[str, Any]) -> None:
        sid = str(params.get("sessionId") or "")
        model_id = str(params.get("modelId") or params.get("value") or "")
        if sid and model_id in AGENTS_BY_MODEL:
            with self._state_lock:
                self._session_models[sid] = model_id
                if sid in self._lazy_sessions:
                    self._lazy_sessions[sid]["model_id"] = model_id
        self._send_result(req_id, {})

    def _handle_session_delete(self, req_id: Any, params: dict[str, Any]) -> None:
        sid = str(params.get("sessionId") or "")
        with self._state_lock:
            self._lazy_sessions.pop(sid, None)
            self._session_models.pop(sid, None)
            self._last_candidates.pop(sid, None)
        # Never kill the user's live Herdr terminal on ACP delete; only unmark synced if bound.
        if self.registry.get(sid) is not None:
            self.registry.update(sid, synced=False)
        self._send_result(req_id, {})

    def _collect_directory_candidates(self, binding: SessionBinding) -> list[dict[str, Any]]:
        """Collect all live Herdr terminals + local disk history sessions for `binding.cwd`."""
        target_cwd = (binding.cwd or "").strip()
        target_key = directory_key(DEFAULT_MACHINE, target_cwd) if target_cwd else ""
        candidates: list[dict[str, Any]] = []
        seen_live_native_ids: set[str] = set()

        # Map tab names & space folders from herdr-app doc
        tab_name_by_addr: dict[str, str] = {}
        space_folder_by_id: dict[str, str] = {}
        try:
            doc_val, _ = self.core.doc_get("herdr-app")
            for sp in (doc_val or {}).get("spaces", []) if isinstance(doc_val, dict) else []:
                if not isinstance(sp, dict):
                    continue
                sid = strip_machine_prefix(str(sp.get("id") or ""), DEFAULT_MACHINE)
                if sid:
                    space_folder_by_id[sid] = str(sp.get("folder") or "")
                for tb in sp.get("tabs") or []:
                    if isinstance(tb, dict):
                        tname = str(tb.get("name") or "")
                        for a in extract_tab_terminals(tb.get("root")):
                            tab_name_by_addr[a] = tname
        except CoreError:
            pass

        # 1. Live Herdr Core terminals in the same project directory
        try:
            for term in self.core.terminal_list(all_terminals=False):
                if term.get("state") != "live":
                    continue
                addr = str(term.get("address") or "")
                labels = term.get("labels") if isinstance(term.get("labels"), dict) else {}
                sp_id = strip_machine_prefix(labels.get("herdr.space"), DEFAULT_MACHINE) or None
                tb_id = strip_machine_prefix(labels.get("herdr.tab"), DEFAULT_MACHINE) or None
                eff_cwd = space_folder_by_id.get(sp_id or "") or str(term.get("cwd") or "")
                same_space = bool(binding.space_id and sp_id and strip_machine_prefix(binding.space_id, DEFAULT_MACHINE) == sp_id)
                same_dir = bool(target_key and (directory_key(DEFAULT_MACHINE, eff_cwd) == target_key or directory_key(DEFAULT_MACHINE, str(term.get("cwd") or "")) == target_key))
                if target_key and not same_space and not same_dir:
                    continue

                resolved = resolve_live_session(term)
                if resolved.native_session_id:
                    seen_live_native_ids.add(resolved.native_session_id.lower())
                raw_status = term.get("status")
                st_key = raw_status.get("state") if isinstance(raw_status, dict) else "unknown"
                st_label = _STATUS_LABELS.get(str(st_key), "未知")
                tname = tab_name_by_addr.get(addr, "")
                raw_title = str(term.get("title") or "").strip()

                if tname and tname.lower() not in _GENERIC_TITLES and not tname.isdigit():
                    title = tname
                elif raw_title and "@" not in raw_title.split(":")[0] and raw_title.lower() not in _GENERIC_TITLES:
                    title = raw_title.rsplit(" | ", 1)[0].strip() if " | " in raw_title else raw_title
                else:
                    title = extract_first_user_title(resolved.provider, resolved.transcript_path) or f"{binding.project_name} · {_PROVIDER_LABELS.get(resolved.provider, resolved.provider)}"

                is_current = bool(
                    binding.terminal_address
                    and addr == binding.terminal_address
                    and (not binding.created_ms or int(term.get("created_ms") or 0) == binding.created_ms)
                )
                candidates.append({
                    "kind": "live",
                    "is_current": is_current,
                    "address": addr,
                    "created_ms": int(term.get("created_ms") or 0),
                    "provider": resolved.provider,
                    "native_session_id": resolved.native_session_id,
                    "transcript_path": resolved.transcript_path,
                    "space_id": sp_id,
                    "tab_id": tb_id,
                    "cwd": eff_cwd or target_cwd,
                    "title": title,
                    "status_label": st_label,
                    "updated_at": "",
                })
        except CoreError:
            pass

        # Put currently bound live session first
        candidates.sort(key=lambda c: (not c["is_current"], -c["created_ms"]))

        # 2. Disk history sessions in the same directory (excluding already-live ones)
        if target_cwd:
            for hist in list_disk_history_sessions(target_cwd, limit=15):
                if hist.native_session_id.lower() in seen_live_native_ids:
                    continue
                candidates.append({
                    "kind": "history",
                    "is_current": False,
                    "address": "",
                    "created_ms": 0,
                    "provider": hist.provider,
                    "native_session_id": hist.native_session_id,
                    "transcript_path": hist.transcript_path,
                    "space_id": binding.space_id,
                    "tab_id": None,
                    "cwd": hist.cwd or target_cwd,
                    "title": hist.title,
                    "status_label": "历史",
                    "updated_at": hist.updated_at,
                })

        return candidates

    def _format_candidates_markdown(self, binding: SessionBinding, candidates: list[dict[str, Any]]) -> str:
        header = f"**当前目录会话列表**（`{binding.cwd}`）\n"
        if not candidates:
            return header + "\n当前目录下暂无在线或历史会话。\n\n发送 `/new codex`、`/new claude` 或 `/new agy` 可直接新建会话。"

        lines = [header]
        for idx, c in enumerate(candidates, start=1):
            plabel = _PROVIDER_LABELS.get(c["provider"], c["provider"])
            if c["kind"] == "live":
                cur_tag = "当前 · " if c["is_current"] else ""
                tag = f"[{cur_tag}在线 · {c['status_label']}]"
                suffix = f" (`{c['address']}`)"
            else:
                tag = "[历史]"
                ts = (c.get("updated_at") or "").replace("T", " ").replace("Z", "")
                suffix = f" _({ts[:16]})_" if ts else ""
            lines.append(f"{idx}. **{tag}** `{plabel}` — {c['title']}{suffix}")

        lines.append("\n发送 `/resume <编号或关键词>` 切换或拉起对应会话，或发送 `/new codex|claude|agy` 新建会话。")
        return "\n".join(lines)

    def _rename_t3_thread_best_effort(self, binding: SessionBinding, new_title: str) -> None:
        if not binding.t3_thread_id or not new_title:
            return
        try:
            with T3Client(timeout=5.0) as t3:
                t3.rename_thread(binding.t3_thread_id, new_title)
        except Exception:
            pass

    def _emit_recent_context_preview(
        self,
        session_id: str,
        provider: str,
        transcript_path: str | None,
        *,
        binding_id: str | None = None,
    ) -> None:
        convo, end_offset = read_conversation_turns(provider, transcript_path, byte_offset=0, max_messages=4)
        if binding_id and transcript_path and end_offset > 0:
            self.registry.update(
                binding_id,
                last_synced_offset=end_offset,
                last_synced_transcript=transcript_path,
            )
        if not convo:
            return
        parts = ["\n**最近对话上下文：**"]
        for ev in convo:
            who = "用户" if ev.kind == "user" else "助手"
            snippet = ev.text.strip().replace("\n", " ")
            if len(snippet) > 180:
                snippet = snippet[:179] + "…"
            parts.append(f"- **{who}**：{snippet}")
        parts.append("\n_发送 `/sync 10` 可查看更完整的电脑端近期对话。_")
        self._emit_text(session_id, "\n".join(parts) + "\n", role="assistant")

    def _format_synced_turns_markdown(
        self,
        turns: list[TranscriptEvent],
        *,
        header: str,
        max_chars_per_msg: int = 1800,
    ) -> str:
        blocks = [f"**{header}**\n"]
        for ev in turns:
            txt = ev.text.strip()
            if len(txt) > max_chars_per_msg:
                txt = txt[: max_chars_per_msg - 1] + "…"
            if ev.kind == "user":
                quoted = "\n".join(f"> {ln}" if ln else ">" for ln in txt.splitlines())
                blocks.append(f"> **你（电脑端）**：\n{quoted}")
            else:
                blocks.append(f"**助手（电脑端）**：\n{txt}")
        return "\n\n---\n\n".join(blocks) + "\n"

    def _request_session_choice_via_elicitation(
        self,
        session_id: str,
        binding: SessionBinding,
        candidates: list[dict[str, Any]],
        cancel_ev: threading.Event,
    ) -> tuple[str, str | None]:
        """Pop T3's native interactive selectable card via ACP `elicitation/create` (mode=form).

        Returns `(status, selected_index_str)` where status is `"selected"`, `"cancelled"`, or `"unsupported"`.
        """
        if not self._supports_form_elicitation or not candidates:
            return "unsupported", None

        one_of: list[dict[str, str]] = []
        for idx, c in enumerate(candidates[:16], start=1):
            plabel = _PROVIDER_LABELS.get(c["provider"], c["provider"])
            if c["kind"] == "live":
                cur_tag = "当前 · " if c["is_current"] else ""
                desc = f"[{cur_tag}在线 · {c['status_label']}] {plabel} · {c['address']}"
            else:
                ts = (c.get("updated_at") or "").replace("T", " ").replace("Z", "")[:16]
                desc = f"[历史] {plabel}" + (f" · {ts}" if ts else "")
            one_of.append({
                "const": str(idx),
                "title": (c["title"] or c["address"] or f"会话 {idx}")[:72],
                "description": desc,
            })

        with self._state_lock:
            self._agent_req_seq += 1
            req_id = self._agent_req_seq
            done_ev = threading.Event()
            box: list[Any] = []
            self._pending_client_replies[req_id] = (done_ev, box)

        self._send({
            "jsonrpc": "2.0",
            "id": req_id,
            "method": "elicitation/create",
            "params": {
                "sessionId": session_id,
                "mode": "form",
                "message": f"请选择要切换或拉起的会话（{binding.cwd}）",
                "requestedSchema": {
                    "type": "object",
                    "required": ["session"],
                    "properties": {
                        "session": {
                            "type": "string",
                            "title": f"切换会话 · {binding.project_name}",
                            "description": f"目录：{binding.cwd}（上下键或点击即可直接切换 / 拉起历史会话）",
                            "oneOf": one_of,
                        }
                    },
                },
            },
        })

        try:
            while not done_ev.is_set() and not cancel_ev.is_set():
                done_ev.wait(timeout=0.25)
            if cancel_ev.is_set() or not box:
                return "cancelled", None
            reply = box[0]
            if isinstance(reply, dict) and reply.get("error"):
                return "unsupported", None
            res = reply.get("result") if isinstance(reply, dict) else None
            if not isinstance(res, dict):
                return "unsupported", None
            action = res.get("action")
            if action == "accept":
                content = res.get("content")
                if isinstance(content, dict) and content.get("session"):
                    return "selected", str(content["session"])
                return "cancelled", None
            if action == "decline":
                return "unsupported", None
            return "cancelled", None
        finally:
            with self._state_lock:
                self._pending_client_replies.pop(req_id, None)

    def _collect_provider_quotas(self, binding: SessionBinding, transcript_path: str | None) -> list[ProviderQuota]:
        t3_quotas: list[ProviderQuota] = []
        try:
            with T3Client(timeout=3.0) as t3:
                cfg = t3.get_config()
                t3_quotas = parse_t3_config_quotas(cfg)
        except Exception:
            t3_quotas = []

        codex_local = read_codex_rate_limits(
            transcript_path if binding.provider == "codex" else None
        )
        merged = merge_provider_quotas(t3_quotas, codex_local)

        # Include Antigravity 5h/weekly quota (from local `/usage` cache or live probe if missing)
        has_agy = any(q.provider == "antigravity" for q in merged)
        agy_snap = read_cached_agy_quota()
        if not has_agy:
            if agy_snap is None:
                try:
                    agy_snap = get_agy_quota(allow_refresh=True)
                except Exception:
                    agy_snap = None
            if agy_snap is not None:
                merged.extend(agy_snapshot_to_provider_quotas(agy_snap))
        elif agy_snap and agy_snap.get("plan"):
            plan_str = str(agy_snap["plan"]).strip()
            merged = [
                ProviderQuota(
                    provider=q.provider,
                    display_name=q.display_name,
                    windows=q.windows,
                    plan_type=q.plan_type or plan_str,
                    checked_at_epoch=q.checked_at_epoch,
                    reset_credits_count=q.reset_credits_count,
                    source=q.source,
                )
                if q.provider == "antigravity"
                else q
                for q in merged
            ]

        merged.sort(key=lambda q: (0 if q.provider == binding.provider else 1, q.display_name))
        return merged

    def _format_quota_markdown(
        self,
        quotas: list[ProviderQuota],
        current_provider: str,
        now_epoch: float | None = None,
    ) -> str:
        lines = ["\n**额度情况（5h / 周额度）**"]
        has_current = any(q.provider == current_provider for q in quotas)
        if not has_current and current_provider in ("antigravity", "claude"):
            plabel = _PROVIDER_LABELS.get(current_provider, current_provider)
            reason = (
                "当前使用非订阅 OAuth 或未上报 5h/周额度"
                if current_provider == "claude"
                else "当前 CLI 未提供 5h/周额度接口"
            )
            lines.append(f"- `{plabel}`：{reason}")

        if not quotas:
            lines.append("- 暂无可读取的 5h / 周额度数据")
            return "\n".join(lines)

        for q in quotas:
            plan_txt = (
                q.plan_type
                if (q.plan_type and any(c.isupper() for c in q.plan_type))
                else (q.plan_type.capitalize() if q.plan_type else "")
            )
            plan_suffix = f"（{plan_txt}）" if plan_txt else ""
            lines.append(f"- **{q.display_name}**{plan_suffix}：")
            for w in q.windows:
                used_i = round(w.used_percent)
                rem_i = max(0, 100 - used_i)
                warn = " ⚠️" if w.used_percent >= 90.0 else ""
                reset_str = format_quota_reset(w.resets_at_epoch, now_epoch=now_epoch)
                reset_part = f"（重置：{reset_str}）" if reset_str else ""
                lines.append(f"  - {w.label}：已用 **{used_i}%** · 剩余 **{rem_i}%**{warn}{reset_part}")
            if q.reset_credits_count and q.reset_credits_count > 0:
                lines.append(f"  - 额度重置券：可用 {q.reset_credits_count} 次")
        return "\n".join(lines)

    def _format_usage_markdown(self, usage: SessionUsage | None) -> str:
        if usage is None:
            return "- 用量：暂无已记录的 Token 用量（未匹配到会话日志或尚未产生模型调用）"
        parts = [
            f"输入 {format_token_count(usage.uncached_input)}",
            f"缓存读取 {format_token_count(usage.cache_read)}",
        ]
        if usage.cache_write > 0:
            parts.append(f"缓存写入 {format_token_count(usage.cache_write)}")
        parts.append(f"输出 {format_token_count(usage.output)}")

        lines = [
            "\n**本会话用量**",
            f"- 请求次数：{usage.requests} 次" + (f"（模型：`{usage.model}`）" if usage.model else ""),
            f"- Token 总计：**{format_token_count(usage.total)}**（{' · '.join(parts)}）",
        ]
        if usage.last_context is not None:
            ctx_line = f"- 最近一轮上下文：{format_token_count(usage.last_context)}"
            if usage.context_window and usage.context_window > 0:
                pct = min(100.0, usage.last_context * 100.0 / usage.context_window)
                ctx_line += f" / {format_token_count(usage.context_window)}（{pct:.1f}%）"
            lines.append(ctx_line)
        if usage.cost_usd is not None and usage.cost_usd > 0:
            lines.append(f"- 估算费用：${usage.cost_usd:.4f}")
        return "\n".join(lines)

    def _switch_to_candidate(self, sid: str, binding: SessionBinding, chosen: dict[str, Any]) -> None:
        old_addr = binding.terminal_address
        plabel = _PROVIDER_LABELS.get(chosen["provider"], chosen["provider"])
        if chosen["kind"] == "live":
            binding = self.registry.update(
                binding.binding_id,
                terminal_address=chosen["address"],
                created_ms=chosen["created_ms"],
                provider=chosen["provider"],
                native_session_id=chosen["native_session_id"],
                transcript_path=chosen["transcript_path"],
                space_id=chosen["space_id"] or binding.space_id,
                tab_id=chosen["tab_id"] or binding.tab_id,
                title=chosen["title"],
                synced=True,
            ) or binding
            try:
                if old_addr and old_addr != chosen["address"]:
                    self.core.terminal_label(old_addr, {"herdr.t3.synced": "0"})
                self.core.terminal_label(
                    chosen["address"],
                    {
                        "herdr.t3.synced": "1",
                        "herdr.t3.binding": binding.binding_id,
                        "herdr.t3.thread": binding.t3_thread_id or "",
                    },
                )
            except CoreError:
                pass
            self._rename_t3_thread_best_effort(binding, binding.title)
            self._emit_text(
                sid,
                f"已切换到在线会话：**{binding.title}**（`{plabel}` · 终端 `{binding.terminal_address}`）。\n",
                role="assistant",
            )
            self._emit_recent_context_preview(sid, binding.provider, binding.transcript_path, binding_id=binding.binding_id)
            return

        # History session on disk -> auto-launch resume in Herdr Core!
        self._emit_text(
            sid,
            f"正在电脑 Herdr 中拉起历史会话：**{chosen['title']}**（`{plabel}`）…\n",
            role="assistant",
        )
        binding = self.registry.update(
            binding.binding_id,
            terminal_address="",
            created_ms=0,
            provider=chosen["provider"],
            native_session_id=chosen["native_session_id"],
            transcript_path=chosen["transcript_path"],
            title=chosen["title"],
            synced=True,
        ) or binding
        binding = self._spawn_or_resume_terminal(binding)
        try:
            if old_addr and old_addr != binding.terminal_address:
                self.core.terminal_label(old_addr, {"herdr.t3.synced": "0"})
        except CoreError:
            pass
        self._rename_t3_thread_best_effort(binding, binding.title)
        self._emit_text(
            sid,
            f"已拉起并绑定到新终端 `{binding.terminal_address}`（桌面 Herdr 已自动接纳），现在可直接继续对话。\n",
            role="assistant",
        )
        self._emit_recent_context_preview(sid, binding.provider, binding.transcript_path, binding_id=binding.binding_id)

    def _handle_slash_command(self, sid: str, clean_text: str, cancel_ev: threading.Event) -> bool:
        """Handle `/resume`, `/sync`, `/new`, `/status` with zero LLM delay."""
        stripped = clean_text.strip()
        if not stripped.startswith("/"):
            return False

        parts = stripped.split(None, 1)
        cmd = parts[0].lower()
        arg = parts[1].strip() if len(parts) > 1 else ""
        if cmd not in ("/sessions", "/list", "/resume", "/sync", "/new", "/status"):
            return False

        binding = self.registry.get(sid)
        if binding is None:
            with self._state_lock:
                lazy = self._lazy_sessions.get(sid)
            if lazy is None:
                self._emit_text(sid, "当前线程尚未绑定项目目录。", role="assistant")
                return True
            hello = self.core.hello()
            core_id = str((hello.get("core") or {}).get("id") or "local")
            cwd = lazy.get("cwd") or os.path.expanduser("~")
            catalog = load_catalog(discover_shared_json_path())
            proj = catalog.find_project_by_folder(cwd, DEFAULT_MACHINE) if catalog else None
            binding = SessionBinding(
                binding_id=sid,
                terminal_address="",
                created_ms=0,
                core_id=core_id,
                provider="codex",
                native_session_id=None,
                transcript_path=None,
                cwd=cwd,
                project_name=proj.name if proj else (os.path.basename(cwd.rstrip("/")) or "Herdr"),
                title=f"{proj.name if proj else 'Herdr'}",
                space_id=self._resolve_space_for_folder(cwd),
                tab_id=None,
                synced=True,
            )
            self.registry.upsert(binding)

        if cmd == "/sync":
            term = self.core.terminal_get(binding.terminal_address) if binding.terminal_address else None
            tpath = binding.transcript_path
            if (not tpath or not os.path.isfile(tpath)) and term and term.get("state") == "live":
                resolved = resolve_live_session(term)
                if resolved.transcript_path:
                    tpath = resolved.transcript_path
                    binding = self.registry.update(
                        binding.binding_id,
                        native_session_id=resolved.native_session_id or binding.native_session_id,
                        transcript_path=tpath,
                    ) or binding
            if (not tpath or not os.path.isfile(tpath)) and binding.native_session_id:
                tpath = find_transcript_by_id(binding.provider, binding.native_session_id, binding.cwd)

            if not tpath or not os.path.isfile(tpath):
                self._emit_text(sid, "当前绑定会话暂无可同步的本地对话日志。", role="assistant")
                return True

            if arg:
                limit = 20 if arg.lower() == "all" else (max(1, min(40, int(arg))) if arg.isdigit() else 10)
                turns, end_offset = read_conversation_turns(binding.provider, tpath, byte_offset=0, max_messages=limit)
                header = f"已同步电脑端最近 {len(turns)} 条对话记录"
            else:
                same_file = binding.last_synced_transcript == tpath and binding.last_synced_offset > 0
                if same_file:
                    turns, end_offset = read_conversation_turns(
                        binding.provider,
                        tpath,
                        byte_offset=binding.last_synced_offset,
                        max_messages=20,
                    )
                    header = f"已同步电脑端新增对话（{len(turns)} 条）"
                else:
                    turns, end_offset = read_conversation_turns(binding.provider, tpath, byte_offset=0, max_messages=10)
                    header = f"已同步电脑端最近 {len(turns)} 条对话记录"

            if end_offset > 0:
                self.registry.update(
                    binding.binding_id,
                    last_synced_offset=end_offset,
                    last_synced_transcript=tpath,
                )

            if not turns:
                self._emit_text(
                    sid,
                    "当前手机端已是最新，电脑端暂无新增对话记录（如需回看历史，可发送 `/sync 10`）。",
                    role="assistant",
                )
                return True

            self._emit_text(sid, self._format_synced_turns_markdown(turns, header=header), role="assistant")
            return True

        if cmd == "/status":
            term = self.core.terminal_get(binding.terminal_address) if binding.terminal_address else None
            live_state = "在线" if (term and term.get("state") == "live") else "未运行（发消息或 /resume 可自动拉起）"
            st_raw = term.get("status") if isinstance(term, dict) else None
            st_label = _STATUS_LABELS.get(str(st_raw.get("state")), "未知") if isinstance(st_raw, dict) else "未知"

            # Refresh transcript path if missing and terminal is live
            tpath = binding.transcript_path
            if (not tpath or not os.path.isfile(tpath)) and term and term.get("state") == "live":
                resolved = resolve_live_session(term)
                if resolved.transcript_path:
                    tpath = resolved.transcript_path
                    binding = self.registry.update(
                        binding.binding_id,
                        native_session_id=resolved.native_session_id or binding.native_session_id,
                        transcript_path=tpath,
                    ) or binding
            if (not tpath or not os.path.isfile(tpath)) and binding.native_session_id:
                tpath = find_transcript_by_id(binding.provider, binding.native_session_id, binding.cwd)

            usage = compute_session_usage(binding.provider, tpath)
            quotas = self._collect_provider_quotas(binding, tpath)
            unsynced_line = ""
            if tpath and os.path.isfile(tpath):
                same_file = binding.last_synced_transcript == tpath and binding.last_synced_offset > 0
                if same_file:
                    missed, _ = read_conversation_turns(
                        binding.provider, tpath, byte_offset=binding.last_synced_offset
                    )
                    if missed:
                        unsynced_line = f"\n- 电脑端新增记录：有 **{len(missed)} 条** 未同步（发 `/sync` 立即同步到手机）"
                else:
                    unsynced_line = "\n- 电脑端记录：发送 `/sync` 可同步电脑端最新对话到手机"
            msg = (
                f"**当前绑定状态**\n"
                f"- 项目：{binding.project_name}（`{binding.cwd}`）\n"
                f"- 标题：{binding.title}\n"
                f"- 终端：`{binding.terminal_address or '未绑定'}`（{live_state} / {st_label}）\n"
                f"- Agent：`{_PROVIDER_LABELS.get(binding.provider, binding.provider)}`"
                + (f"\n- 会话 ID：`{binding.native_session_id}`" if binding.native_session_id else "")
                + unsynced_line
                + "\n"
                + self._format_quota_markdown(quotas, binding.provider)
                + "\n"
                + self._format_usage_markdown(usage)
            )
            self._emit_text(sid, msg, role="assistant")
            return True

        if cmd == "/new":
            key_raw = arg.lower()
            provider = "codex"
            if key_raw in ("claude", "claude-code", "claudecode"):
                provider = "claude"
            elif key_raw in ("agy", "antigravity", "antigravity-cli"):
                provider = "antigravity"
            elif key_raw in ("", "codex"):
                provider = "codex"
            else:
                self._emit_text(sid, "不支持的 Agent 类型，请使用 `/new codex`、`/new claude` 或 `/new agy`。", role="assistant")
                return True

            plabel = _PROVIDER_LABELS[provider]
            new_title = f"{binding.project_name} · {plabel}"
            binding = self.registry.update(
                binding.binding_id,
                provider=provider,
                native_session_id=None,
                transcript_path=None,
                title=new_title,
            ) or binding
            binding = self._spawn_or_resume_terminal(binding)
            self._rename_t3_thread_best_effort(binding, new_title)
            self._emit_text(
                sid,
                f"已在 `{binding.cwd}` 新建 **{plabel}** 会话（终端 `{binding.terminal_address}`），桌面 Herdr 将自动接纳。现在可直接发送消息。",
                role="assistant",
            )
            return True

        # Unified `/resume` (with `/sessions` and `/list` kept as aliases)
        if cmd in ("/resume", "/sessions", "/list"):
            if not arg:
                candidates = self._collect_directory_candidates(binding)
                with self._state_lock:
                    self._last_candidates[sid] = candidates
                if not candidates:
                    self._emit_text(
                        sid,
                        f"**{binding.project_name}**（`{binding.cwd}`）下暂无在线或历史会话。\n\n发送 `/new codex`、`/new claude` 或 `/new agy` 可直接新建会话。",
                        role="assistant",
                    )
                    return True

                # Try native T3 interactive picker card first!
                pick_status, picked_val = self._request_session_choice_via_elicitation(
                    sid, binding, candidates, cancel_ev
                )
                if pick_status == "selected" and picked_val and picked_val.isdigit():
                    idx = int(picked_val) - 1
                    if 0 <= idx < len(candidates):
                        self._switch_to_candidate(sid, binding, candidates[idx])
                        return True
                if pick_status == "cancelled":
                    self._emit_text(sid, "已取消切换会话。", role="assistant")
                    return True

                # Fallback for clients without form elicitation
                self._emit_text(sid, self._format_candidates_markdown(binding, candidates), role="assistant")
                return True

            # Direct `/resume <index or keyword>`
            with self._state_lock:
                candidates = list(self._last_candidates.get(sid) or [])
            if not candidates:
                candidates = self._collect_directory_candidates(binding)
                with self._state_lock:
                    self._last_candidates[sid] = candidates

            chosen: dict[str, Any] | None = None
            if arg.isdigit():
                idx = int(arg) - 1
                if 0 <= idx < len(candidates):
                    chosen = candidates[idx]
            else:
                low = arg.lower()
                for c in candidates:
                    if (
                        (c["address"] and c["address"].lower() == low)
                        or (c["native_session_id"] and c["native_session_id"].lower().startswith(low))
                        or low in (c["title"] or "").lower()
                        or low in (c["provider"] or "").lower()
                    ):
                        chosen = c
                        break

            if chosen is None:
                self._emit_text(
                    sid,
                    f"未找到匹配的会话 `{arg}`。直接发送 `/resume` 即可弹出完整会话列表选择。",
                    role="assistant",
                )
                return True

            self._switch_to_candidate(sid, binding, chosen)
            return True

        return False

    def _run_prompt_worker(self, req_id: Any, params: dict[str, Any]) -> None:
        sid = str(params.get("sessionId") or "")
        cancel_ev = threading.Event()
        with self._state_lock:
            self._cancel_events[sid] = cancel_ev

        phone_turn_marked = False
        try:
            user_text = extract_clean_user_prompt(params.get("prompt"))
            if not user_text:
                self._send_result(req_id, {"stopReason": "end_turn"})
                return

            # Fast path: PC-to-Phone auto-mirror ticket -> emit PC reply directly with ZERO echo to PC terminal!
            mirror_ticket = self.mirror_store.pop_matching_ticket(sid, user_text)
            if mirror_ticket is not None:
                assistant_text = str(mirror_ticket.get("assistant_text") or "").strip()
                if assistant_text:
                    self._emit_text(sid, assistant_text, role="assistant")
                mt_path = mirror_ticket.get("transcript_path")
                mt_off = int(mirror_ticket.get("end_offset") or 0)
                if mt_path and mt_off > 0:
                    self.registry.update(
                        sid,
                        last_synced_offset=mt_off,
                        last_synced_transcript=str(mt_path),
                    )
                self._send_result(req_id, {"stopReason": "end_turn"})
                return

            if self._handle_slash_command(sid, user_text, cancel_ev):
                self._send_result(req_id, {"stopReason": "end_turn"})
                return

            # Mark phone-originated turn active BEFORE sending to Herdr Core so background watcher skips it
            self.mirror_store.mark_phone_turn_active(sid)
            phone_turn_marked = True

            binding, term, _was_resumed = self._ensure_live_binding(sid)
            addr = binding.terminal_address
            before_turn = int(term.get("turn") or 0)
            before_reported = bool(term.get("reported") or term.get("status") is not None)
            before_screen = ""
            try:
                before_screen = self.core.terminal_read(addr)
            except CoreError:
                pass

            tpath = binding.transcript_path
            if (not tpath or not os.path.isfile(tpath)) and binding.native_session_id:
                tpath = find_transcript_by_id(binding.provider, binding.native_session_id, binding.cwd)

            # Auto-catch-up any PC-side Herdr turns that occurred since the last synced offset
            if (
                tpath
                and os.path.isfile(tpath)
                and binding.last_synced_transcript == tpath
                and binding.last_synced_offset > 0
                and os.path.getsize(tpath) > binding.last_synced_offset
            ):
                missed_turns, caught_offset = read_conversation_turns(
                    binding.provider,
                    tpath,
                    byte_offset=binding.last_synced_offset,
                    max_messages=8,
                )
                if missed_turns:
                    self._emit_text(
                        sid,
                        self._format_synced_turns_markdown(
                            missed_turns,
                            header=f"已自动补齐电脑端新增对话（{len(missed_turns)} 条）",
                            max_chars_per_msg=900,
                        )
                        + "\n---\n\n",
                        role="assistant",
                    )
                if caught_offset > 0:
                    self.registry.update(
                        binding.binding_id,
                        last_synced_offset=caught_offset,
                        last_synced_transcript=tpath,
                    )

            byte_offset = os.path.getsize(tpath) if (tpath and os.path.isfile(tpath)) else 0

            # Deliver user's reply directly to the live Herdr terminal (<20ms)
            self.core.terminal_send(addr, user_text)

            emitted_tools: set[str] = set()
            emitted_assistant = False
            saw_working = False
            handled_blocked_turn = -1
            start_ts = time.monotonic()
            last_screen = before_screen
            last_screen_change = start_ts

            while not cancel_ev.is_set():
                time.sleep(0.2)
                elapsed = time.monotonic() - start_ts

                fresh = self.core.terminal_get(addr)
                if fresh is None or fresh.get("state") != "live":
                    break

                # Lazy-discover transcript path if agent just created its session file
                if not tpath or not os.path.isfile(tpath):
                    resolved = resolve_live_session(fresh)
                    if resolved.transcript_path and os.path.isfile(resolved.transcript_path):
                        tpath = resolved.transcript_path
                        byte_offset = 0
                        self.registry.update(
                            binding.binding_id,
                            native_session_id=resolved.native_session_id or binding.native_session_id,
                            transcript_path=tpath,
                        )

                # Stream new structured JSONL events immediately
                if tpath and os.path.isfile(tpath):
                    new_events, byte_offset = read_transcript_events(binding.provider, tpath, byte_offset=byte_offset)
                    for ev in new_events:
                        if self._emit_transcript_event(sid, ev, emitted_tools):
                            emitted_assistant = True

                raw_status = fresh.get("status")
                status_state = raw_status.get("state") if isinstance(raw_status, dict) else None
                cur_turn = int(fresh.get("turn") or 0)
                is_agent_reporting = before_reported or bool(fresh.get("reported")) or status_state is not None

                if status_state == "working":
                    saw_working = True
                    handled_blocked_turn = -1
                    continue

                if status_state == "blocked" and handled_blocked_turn != cur_turn:
                    handled_blocked_turn = cur_turn
                    excerpt = ""
                    try:
                        excerpt = strip_ansi(self.core.terminal_read(addr))
                    except CoreError:
                        pass
                    tail_lines = [ln.rstrip() for ln in excerpt.splitlines() if ln.strip()][-18:]
                    prompt_text = "\n".join(tail_lines) or "原终端正等待确认操作"
                    choice = self._request_permission_from_client(sid, prompt_text, cancel_ev)
                    if cancel_ev.is_set():
                        break
                    self._apply_permission_choice(addr, choice)
                    saw_working = True
                    time.sleep(0.3)
                    continue

                if is_agent_reporting:
                    # Turn finished when turn counter advanced or status left working -> idle/done
                    if cur_turn > before_turn or (saw_working and status_state in ("idle", "done", "error")):
                        # Give JSONL 350ms to flush final assistant message
                        time.sleep(0.35)
                        if tpath and os.path.isfile(tpath):
                            final_events, byte_offset = read_transcript_events(
                                binding.provider, tpath, byte_offset=byte_offset
                            )
                            for ev in final_events:
                                if self._emit_transcript_event(sid, ev, emitted_tools):
                                    emitted_assistant = True
                        break
                    if elapsed > 1800:
                        break
                else:
                    # Plain shell / non-7501 program: watch screen delta and settle
                    try:
                        cur_screen = self.core.terminal_read(addr)
                    except CoreError:
                        cur_screen = last_screen
                    if cur_screen != last_screen:
                        last_screen = cur_screen
                        last_screen_change = time.monotonic()
                    quiet_for = time.monotonic() - last_screen_change
                    if (last_screen != before_screen and quiet_for >= 1.0) or elapsed >= 8.0:
                        break

            if cancel_ev.is_set():
                self._send_result(req_id, {"stopReason": "cancelled"})
                return

            # Fallback to clean screen diff if no structured assistant message was emitted
            if not emitted_assistant:
                try:
                    after_screen = self.core.terminal_read(addr)
                except CoreError:
                    after_screen = last_screen
                diff_txt = screen_diff_text(before_screen, after_screen)
                if diff_txt:
                    self._emit_text(sid, f"```text\n{diff_txt}\n```", role="assistant")
                else:
                    self._emit_text(sid, f"已送达 Herdr 终端 `{addr}`（无新增输出）。", role="assistant")

            if tpath and os.path.isfile(tpath) and byte_offset > 0:
                self.registry.update(
                    binding.binding_id,
                    last_synced_offset=byte_offset,
                    last_synced_transcript=tpath,
                )

            self._send_result(req_id, {"stopReason": "end_turn"})
        except Exception as exc:
            self._emit_text(sid, f"Herdr 桥接出错：{exc}", role="assistant")
            self._send_result(req_id, {"stopReason": "end_turn"})
        finally:
            if phone_turn_marked:
                self.mirror_store.clear_phone_turn_active(sid)
            with self._state_lock:
                self._cancel_events.pop(sid, None)

    def _handle_session_cancel(self, params: dict[str, Any]) -> None:
        sid = str(params.get("sessionId") or "")
        with self._state_lock:
            ev = self._cancel_events.get(sid)
        if ev is not None:
            ev.set()
        binding = self.registry.get(sid)
        if binding and binding.terminal_address:
            try:
                self.core.terminal_interrupt(binding.terminal_address)
            except CoreError:
                pass

    def handle_message(self, msg: dict[str, Any]) -> None:
        method = msg.get("method")
        req_id = msg.get("id")
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

        # Response from T3 client to an agent-initiated request (e.g., session/request_permission)
        if method is None and req_id is not None:
            with self._state_lock:
                pending = self._pending_client_replies.get(req_id)
            if pending is not None:
                done_ev, box = pending
                box.append(msg)
                done_ev.set()
            return

        if method == "initialize":
            self._handle_initialize(req_id, params)
        elif method == "session/list":
            self._handle_session_list(req_id, params)
        elif method == "session/new":
            self._handle_session_new(req_id, params)
        elif method == "session/resume":
            self._handle_session_resume_or_load(req_id, params, is_load=False)
        elif method == "session/load":
            self._handle_session_resume_or_load(req_id, params, is_load=True)
        elif method in ("session/set_model", "session/set_config_option"):
            self._handle_session_set_model(req_id, params)
        elif method == "session/delete":
            self._handle_session_delete(req_id, params)
        elif method == "session/close":
            if req_id is not None:
                self._send_result(req_id, {})
        elif method == "session/cancel":
            self._handle_session_cancel(params)
        elif method == "session/prompt":
            self._active_workers = [w for w in self._active_workers if w.is_alive()]
            t = threading.Thread(target=self._run_prompt_worker, args=(req_id, params), daemon=True)
            self._active_workers.append(t)
            t.start()
        elif req_id is not None:
            self._send_result(req_id, {})

    def serve_forever(self) -> int:
        try:
            for raw in self.stdin:
                line = raw.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if isinstance(msg, dict):
                    self.handle_message(msg)
        finally:
            with self._state_lock:
                for ev in self._cancel_events.values():
                    ev.set()
            for t in self._active_workers:
                t.join(timeout=1.5)
            self.core.close()
        return 0


def main() -> int:
    server = HerdrAcpServer()
    return server.serve_forever()


if __name__ == "__main__":
    raise SystemExit(main())
