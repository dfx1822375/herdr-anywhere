"""CLI (`herdr-t3-sync`) invoked by Windows Herdr mods or WSL shell to sync sessions into T3."""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any

from . import __version__
from .catalog import directory_key, load_catalog
from .config import (
    DEFAULT_ACP_BIN,
    DEFAULT_MACHINE,
    DEFAULT_PROVIDER_INSTANCE_ID,
    discover_shared_json_path,
)
from .core_client import (
    CoreClient,
    CoreError,
    extract_tab_terminals,
    strip_machine_prefix,
    strip_terminal_machine_prefix,
)
from .registry import BindingRegistry, SessionBinding, make_binding_id
from .session_resolver import (
    detect_provider_from_terminal,
    extract_first_user_title,
    resolve_live_session,
)
from .t3_rpc import T3Client, T3RpcError, ensure_t3_project


STATUS_LABELS = {
    "working": "运行中",
    "blocked": "待确认",
    "idle": "空闲",
    "done": "已完成",
    "error": "异常",
}

PROVIDER_LABELS = {
    "codex": "Codex",
    "claude": "Claude Code",
    "antigravity": "Antigravity",
    "shell": "终端",
}

_GENERIC_TITLES = frozenset({
    "codex",
    "claude",
    "claude code",
    "antigravity",
    "agy",
    "shell",
    "bash",
    "zsh",
    "sh",
    "终端",
})


def derive_session_title(
    *,
    term: dict[str, Any],
    provider: str,
    project_name: str,
    tab_name: str = "",
    transcript_path: str | None = None,
    title_override: str | None = None,
) -> str:
    """Derive a clean, human-readable title (avoiding opaque Core addresses like `t3w`)."""
    if title_override and title_override.strip():
        return title_override.strip()

    clean_tab = (tab_name or "").strip()
    if clean_tab and clean_tab.lower() not in _GENERIC_TITLES and not clean_tab.isdigit():
        return clean_tab

    raw_title = str(term.get("title") or "").strip()
    if raw_title and "@" not in raw_title.split(":")[0] and raw_title.lower() not in _GENERIC_TITLES:
        # Strip trailing ` | <folder>` suffix that Codex CLI appends
        if " | " in raw_title:
            head = raw_title.rsplit(" | ", 1)[0].strip()
            if head:
                return head
        return raw_title

    first_prompt = extract_first_user_title(provider, transcript_path)
    if first_prompt:
        return first_prompt

    plabel = PROVIDER_LABELS.get(provider, provider)
    if project_name and project_name != plabel:
        return f"{project_name} · {plabel}"
    return plabel


def collect_herdr_sessions(core: CoreClient, registry: BindingRegistry) -> list[dict[str, Any]]:
    """Collect all live Herdr Core sessions enriched with catalog project/group & T3 sync state."""
    hello = core.hello()
    core_id = str((hello.get("core") or {}).get("id") or "local")
    doc_val, _ = core.doc_get("herdr-app")
    live_terms = core.terminal_list(all_terminals=False)
    catalog = load_catalog(discover_shared_json_path())

    # Index layout spaces & tabs for names and ordering
    tab_meta_by_addr: dict[str, dict[str, Any]] = {}
    space_by_id: dict[str, dict[str, Any]] = {}
    ordered_addrs: list[str] = []

    for sp in (doc_val or {}).get("spaces", []) if isinstance(doc_val, dict) else []:
        if not isinstance(sp, dict):
            continue
        sid = strip_machine_prefix(str(sp.get("id") or ""), DEFAULT_MACHINE)
        if not sid:
            continue
        space_by_id[sid] = {
            "id": sid,
            "name": str(sp.get("name") or ""),
            "folder": str(sp.get("folder") or ""),
        }
        for tb in sp.get("tabs") or []:
            if not isinstance(tb, dict):
                continue
            tid = strip_machine_prefix(str(tb.get("id") or ""), DEFAULT_MACHINE)
            tname = str(tb.get("name") or "")
            addrs = extract_tab_terminals(tb.get("root"))
            for idx, addr in enumerate(addrs, start=1):
                ordered_addrs.append(addr)
                tab_meta_by_addr[addr] = {
                    "space_id": sid,
                    "tab_id": tid,
                    "tab_name": tname,
                    "pane_index": idx,
                    "pane_count": len(addrs),
                }

    live_by_addr = {
        str(t.get("address")): t
        for t in live_terms
        if isinstance(t.get("address"), str) and t.get("state") == "live"
    }
    for addr in live_by_addr:
        if addr not in ordered_addrs:
            ordered_addrs.append(addr)

    items: list[dict[str, Any]] = []
    for addr in ordered_addrs:
        term = live_by_addr.get(addr)
        if not term:
            continue
        created_ms = int(term.get("created_ms") or 0)
        labels = term.get("labels") if isinstance(term.get("labels"), dict) else {}
        if labels.get("herdr.internal") == "quota-probe":
            continue
        tmeta = tab_meta_by_addr.get(addr) or {}
        space_id = tmeta.get("space_id") or strip_machine_prefix(labels.get("herdr.space"), DEFAULT_MACHINE) or None
        tab_id = tmeta.get("tab_id") or strip_machine_prefix(labels.get("herdr.tab"), DEFAULT_MACHINE) or None
        sp_info = space_by_id.get(space_id or "") or {}

        cwd = sp_info.get("folder") or str(term.get("cwd") or "")
        proj = catalog.find_project_by_folder(cwd, DEFAULT_MACHINE) if (catalog and cwd) else None
        group_path = catalog.group_path(proj.group) if (catalog and proj and proj.group) else ""
        project_name = (
            (proj.name if proj else "")
            or sp_info.get("name")
            or (os.path.basename(cwd.rstrip("/")) if cwd else "")
            or "独立终端"
        )

        provider = detect_provider_from_terminal(term)
        raw_status = term.get("status")
        status_key = raw_status.get("state") if isinstance(raw_status, dict) else "unknown"
        status_label = STATUS_LABELS.get(str(status_key), "未知")

        tab_name = str(tmeta.get("tab_name") or "").strip()
        binding_id = make_binding_id(core_id, addr, created_ms)
        binding = registry.get(binding_id) or registry.find_by_terminal(addr, created_ms)
        if binding is None and isinstance(labels.get("herdr.t3.binding"), str):
            binding = registry.get(labels["herdr.t3.binding"])

        resolved_hint = None
        if binding is None and provider in ("codex", "claude", "antigravity"):
            resolved_hint = resolve_live_session(term)
            if resolved_hint.native_session_id:
                matched = registry.find_by_native_session(
                    resolved_hint.native_session_id,
                    provider=resolved_hint.provider if resolved_hint.provider != "shell" else provider,
                    synced_only=True,
                )
                if matched is not None:
                    binding = registry.update(
                        matched.binding_id,
                        terminal_address=addr,
                        created_ms=created_ms,
                        transcript_path=resolved_hint.transcript_path or matched.transcript_path,
                        space_id=space_id or matched.space_id,
                        tab_id=tab_id or matched.tab_id,
                    ) or matched
                    try:
                        core.terminal_label(
                            addr,
                            {
                                "herdr.t3.synced": "1",
                                "herdr.t3.binding": binding.binding_id,
                                "herdr.t3.thread": binding.t3_thread_id or "",
                            },
                        )
                    except CoreError:
                        pass

        tpath = binding.transcript_path if binding else None
        if not tpath:
            if resolved_hint is None:
                resolved_hint = resolve_live_session(term)
            tpath = resolved_hint.transcript_path

        title = derive_session_title(
            term=term,
            provider=provider,
            project_name=project_name,
            tab_name=tab_name,
            transcript_path=tpath,
        )
        if tmeta.get("pane_count", 1) > 1:
            title = f"{title} (窗格{tmeta['pane_index']})"

        synced = bool(binding and binding.synced and binding.t3_thread_id)
        items.append({
            "address": addr,
            "full_address": f"{DEFAULT_MACHINE}/{addr}",
            "created_ms": created_ms,
            "core_id": core_id,
            "binding_id": binding.binding_id if binding else binding_id,
            "project_name": project_name,
            "group_path": group_path,
            "cwd": cwd,
            "space_id": space_id,
            "tab_id": tab_id,
            "title": title,
            "provider": provider,
            "provider_label": PROVIDER_LABELS.get(provider, provider),
            "status_key": status_key or "unknown",
            "status_label": status_label,
            "synced": synced,
            "t3_thread_id": binding.t3_thread_id if binding else None,
            "t3_project_id": binding.t3_project_id if binding else None,
            "native_session_id": binding.native_session_id if binding else None,
        })
    return items


def attach_terminal_to_t3(
    core: CoreClient,
    registry: BindingRegistry,
    t3: T3Client,
    address: str,
    *,
    project_name_override: str | None = None,
    title_override: str | None = None,
    cwd_override: str | None = None,
) -> dict[str, Any]:
    """Bind a Herdr terminal and import it into T3 as a native chat thread."""
    local_addr = strip_terminal_machine_prefix(address, DEFAULT_MACHINE)
    term = core.terminal_get(local_addr)
    if not term or term.get("state") != "live":
        raise CoreError(f"终端 {local_addr} 不存在或已结束。")

    hello = core.hello()
    core_id = str((hello.get("core") or {}).get("id") or "local")
    created_ms = int(term.get("created_ms") or 0)
    labels = term.get("labels") if isinstance(term.get("labels"), dict) else {}
    space_id = strip_machine_prefix(labels.get("herdr.space"), DEFAULT_MACHINE) or None
    tab_id = strip_machine_prefix(labels.get("herdr.tab"), DEFAULT_MACHINE) or None

    # Resolve project folder from herdr-app space doc first (fallback to override/cwd)
    space_folder = ""
    space_name = ""
    tab_name = ""
    doc_val, _ = core.doc_get("herdr-app")
    if isinstance(doc_val, dict):
        for sp in doc_val.get("spaces") or []:
            if not isinstance(sp, dict):
                continue
            sid = strip_machine_prefix(str(sp.get("id") or ""), DEFAULT_MACHINE)
            if space_id and sid == space_id:
                space_folder = str(sp.get("folder") or "")
                space_name = str(sp.get("name") or "")
                for tb in sp.get("tabs") or []:
                    if isinstance(tb, dict) and local_addr in extract_tab_terminals(tb.get("root")):
                        tab_name = str(tb.get("name") or "")
                        break

    cwd = (cwd_override or "").strip() or space_folder or str(term.get("cwd") or "") or os.path.expanduser("~")
    catalog = load_catalog(discover_shared_json_path())
    proj = catalog.find_project_by_folder(cwd, DEFAULT_MACHINE) if catalog else None
    project_name = (project_name_override or "").strip() or (proj.name if proj else "") or space_name or os.path.basename(cwd.rstrip("/")) or "Herdr"

    resolved = resolve_live_session(term)
    title = derive_session_title(
        term=term,
        provider=resolved.provider,
        project_name=project_name,
        tab_name=tab_name,
        transcript_path=resolved.transcript_path,
        title_override=title_override,
    )

    existing_bid = labels.get("herdr.t3.binding") if isinstance(labels.get("herdr.t3.binding"), str) else None
    existing = registry.get(existing_bid) if existing_bid else None
    if existing is None and resolved.native_session_id:
        existing = registry.find_by_native_session(
            resolved.native_session_id,
            provider=resolved.provider if resolved.provider != "shell" else None,
            synced_only=False,
        )
    binding_id = (existing.binding_id if existing else None) or existing_bid or make_binding_id(core_id, local_addr, created_ms)
    if existing is None:
        existing = registry.get(binding_id)

    binding = SessionBinding(
        binding_id=binding_id,
        terminal_address=local_addr,
        created_ms=created_ms,
        core_id=core_id,
        provider=resolved.provider,
        native_session_id=resolved.native_session_id or (existing.native_session_id if existing else None),
        transcript_path=resolved.transcript_path or (existing.transcript_path if existing else None),
        cwd=cwd,
        project_name=project_name,
        title=title,
        space_id=space_id,
        tab_id=tab_id,
        t3_project_id=existing.t3_project_id if existing else None,
        t3_thread_id=existing.t3_thread_id if existing else None,
        synced=True,
        last_synced_offset=existing.last_synced_offset if existing else 0,
        last_synced_transcript=existing.last_synced_transcript if existing else None,
    )
    registry.upsert(binding)

    # 1. Ensure local `herdr` ACP provider is registered in T3
    t3.ensure_herdr_provider()
    # 2. Ensure matching project exists in T3
    t3_project_id = ensure_t3_project(cwd, project_name)
    # 3. Import session into T3 as a native chat thread
    imp = t3.import_acp_session(
        project_id=t3_project_id,
        session_id=binding.binding_id,
        title=title,
        updated_at=binding.updated_at,
    )
    thread_id = str(imp.get("threadId") or "")
    if not thread_id:
        raise T3RpcError(f"T3 未返回 threadId: {imp}")

    # Ensure existing imported threads also pick up the latest human-readable title
    if not imp.get("imported", True) and title:
        try:
            t3.rename_thread(thread_id, title)
        except T3RpcError:
            pass

    binding = registry.update(
        binding.binding_id,
        t3_project_id=t3_project_id,
        t3_thread_id=thread_id,
        synced=True,
    ) or binding

    # Label terminal in Core so Herdr UI can also see sync state immediately
    try:
        core.terminal_label(
            local_addr,
            {
                "herdr.t3.synced": "1",
                "herdr.t3.binding": binding.binding_id,
                "herdr.t3.thread": thread_id,
            },
        )
    except CoreError:
        pass

    return {
        "ok": True,
        "address": local_addr,
        "binding_id": binding.binding_id,
        "t3_project_id": t3_project_id,
        "t3_thread_id": thread_id,
        "provider": binding.provider,
        "native_session_id": binding.native_session_id,
        "title": binding.title,
    }


def detach_terminal_from_t3(
    core: CoreClient,
    registry: BindingRegistry,
    t3: T3Client | None,
    address: str,
    *,
    archive: bool = False,
) -> dict[str, Any]:
    local_addr = strip_terminal_machine_prefix(address, DEFAULT_MACHINE)
    term = core.terminal_get(local_addr)
    binding = None
    if term:
        labels = term.get("labels") if isinstance(term.get("labels"), dict) else {}
        if isinstance(labels.get("herdr.t3.binding"), str):
            binding = registry.get(labels["herdr.t3.binding"])
    if binding is None:
        binding = registry.find_by_terminal(local_addr)

    archived = False
    thread_id = binding.t3_thread_id if binding else None
    if binding is not None:
        registry.update(binding.binding_id, synced=False)
        if archive and thread_id and t3 is not None:
            try:
                t3.archive_thread(thread_id)
                archived = True
            except T3RpcError:
                pass

    if term and term.get("state") == "live":
        try:
            core.terminal_label(local_addr, {"herdr.t3.synced": "0"})
        except CoreError:
            pass

    return {
        "ok": True,
        "address": local_addr,
        "binding_id": binding.binding_id if binding else None,
        "t3_thread_id": thread_id,
        "archived": archived,
    }


def attach_project_to_t3(
    core: CoreClient,
    registry: BindingRegistry,
    t3: T3Client,
    folder: str,
    *,
    project_name_override: str | None = None,
    sync_all: bool = False,
) -> dict[str, Any]:
    """Attach a project entry (or all live sessions in that project) to T3.

    When `sync_all=False`, syncs a single entry thread for the project (using the newest
    live terminal if present, or creating a project-level entry binding if none is running)
    so the user can switch/resume any session in that directory via `/sessions` and `/resume`.
    """
    clean_folder = (folder or "").strip()
    if not clean_folder or not os.path.isdir(clean_folder):
        raise CoreError(f"项目目录不存在或无效: {clean_folder}")

    target_key = directory_key(DEFAULT_MACHINE, clean_folder)
    catalog = load_catalog(discover_shared_json_path())
    proj = catalog.find_project_by_folder(clean_folder, DEFAULT_MACHINE) if catalog else None
    project_name = (project_name_override or "").strip() or (proj.name if proj else "") or os.path.basename(clean_folder.rstrip("/")) or "Herdr"

    sessions = collect_herdr_sessions(core, registry)
    matching = [s for s in sessions if directory_key(DEFAULT_MACHINE, s["cwd"]) == target_key]

    if sync_all and matching:
        attached = [
            attach_terminal_to_t3(core, registry, t3, s["address"], project_name_override=project_name, cwd_override=clean_folder)
            for s in matching
        ]
        return {
            "ok": True,
            "mode": "all",
            "project_name": project_name,
            "folder": clean_folder,
            "attached": attached,
            "count": len(attached),
        }

    if matching:
        # Prefer an already-synced session in this project, else newest live terminal
        chosen = next((s for s in matching if s["synced"]), None) or max(matching, key=lambda s: s["created_ms"])
        res = attach_terminal_to_t3(core, registry, t3, chosen["address"], project_name_override=project_name, cwd_override=clean_folder)
        res["mode"] = "project_entry"
        res["other_live_count"] = max(0, len(matching) - 1)
        return res

    # No live terminal in this project yet -> create a clean project entry binding so user can /sessions, /resume, or /new on mobile!
    hello = core.hello()
    core_id = str((hello.get("core") or {}).get("id") or "local")
    import hashlib

    folder_hash = hashlib.sha1(clean_folder.encode("utf-8")).hexdigest()[:10]
    binding_id = f"herdr-proj-{core_id[:8]}-{folder_hash}"
    existing = registry.get(binding_id)
    title = f"{project_name} · Herdr"
    binding = SessionBinding(
        binding_id=binding_id,
        terminal_address=existing.terminal_address if existing else "",
        created_ms=existing.created_ms if existing else 0,
        core_id=core_id,
        provider=existing.provider if existing else "codex",
        native_session_id=existing.native_session_id if existing else None,
        transcript_path=existing.transcript_path if existing else None,
        cwd=clean_folder,
        project_name=project_name,
        title=title,
        space_id=existing.space_id if existing else None,
        tab_id=existing.tab_id if existing else None,
        t3_project_id=existing.t3_project_id if existing else None,
        t3_thread_id=existing.t3_thread_id if existing else None,
        synced=True,
    )
    registry.upsert(binding)
    t3.ensure_herdr_provider()
    t3_project_id = ensure_t3_project(clean_folder, project_name)
    imp = t3.import_acp_session(project_id=t3_project_id, session_id=binding_id, title=title, updated_at=binding.updated_at)
    thread_id = str(imp.get("threadId") or "")
    if not thread_id:
        raise T3RpcError(f"T3 未返回 threadId: {imp}")
    registry.update(binding_id, t3_project_id=t3_project_id, t3_thread_id=thread_id, synced=True)
    return {
        "ok": True,
        "mode": "project_entry_empty",
        "project_name": project_name,
        "folder": clean_folder,
        "binding_id": binding_id,
        "t3_project_id": t3_project_id,
        "t3_thread_id": thread_id,
        "title": title,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="herdr-t3-sync", description="将 Herdr 会话勾选接入 T3 原生聊天")
    parser.add_argument("-V", "--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_list = sub.add_parser("list", help="列出所有 Herdr 会话及其 T3 接入状态")
    p_list.add_argument("--json", action="store_true", dest="as_json", help="输出 JSON")

    p_att = sub.add_parser("attach", help="将指定 Herdr 终端接入 T3 原生聊天")
    p_att.add_argument("terminal", help="终端地址，如 t3m 或 wsl/t3m")
    p_att.add_argument("--project-name", help="覆盖项目名称")
    p_att.add_argument("--title", help="覆盖线程标题")
    p_att.add_argument("--cwd", help="覆盖工作目录")
    p_att.add_argument("--json", action="store_true", dest="as_json", help="输出 JSON")

    p_proj = sub.add_parser("attach-project", help="按项目目录一键接入 T3（单入口支持 /resume，或 --all 同步全部在线会话）")
    p_proj.add_argument("folder", help="项目 Linux 目录路径")
    p_proj.add_argument("--project-name", help="覆盖项目名称")
    p_proj.add_argument("--all", action="store_true", dest="sync_all", help="同步该项目全部在线会话")
    p_proj.add_argument("--json", action="store_true", dest="as_json", help="输出 JSON")

    p_det = sub.add_parser("detach", help="取消指定 Herdr 终端的 T3 接入")
    p_det.add_argument("terminal", help="终端地址，如 t3m 或 wsl/t3m")
    p_det.add_argument("--archive", action="store_true", help="同时在 T3 归档对应线程")
    p_det.add_argument("--json", action="store_true", dest="as_json", help="输出 JSON")

    p_batch = sub.add_parser("batch", help="批量接入/取消接入多个 Herdr 终端")
    p_batch.add_argument("--attach", default="", help="逗号分隔的待接入终端地址")
    p_batch.add_argument("--detach", default="", help="逗号分隔的待取消终端地址")
    p_batch.add_argument("--archive", action="store_true", help="取消时同时归档 T3 线程")
    p_batch.add_argument("--json", action="store_true", dest="as_json", help="输出 JSON")

    p_setup = sub.add_parser("setup", help="向 T3 注册本地 Herdr ACP Provider")
    p_setup.add_argument("--acp-bin", default=DEFAULT_ACP_BIN)
    p_setup.add_argument("--refresh", action="store_true", help="强制触发 T3 重新探测斜杠命令与能力")

    p_unreg = sub.add_parser("unregister", help="从 T3 移除本地 Herdr ACP Provider")
    p_status = sub.add_parser("status", help="检查 Herdr Core 与 T3 Bridge 状态")
    p_status.add_argument("--json", action="store_true", dest="as_json")

    args = parser.parse_args(argv)
    core = CoreClient()
    registry = BindingRegistry()

    try:
        if args.cmd == "setup":
            if args.refresh:
                import subprocess
                subprocess.run(["pkill", "-f", "herdr_t3_bridge.acp_server"], check=False)
            with T3Client() as t3:
                if args.refresh:
                    t3.remove_herdr_provider()
                changed = t3.ensure_herdr_provider(command_path=args.acp_bin)
                quota_changed = t3.ensure_agy_quota_source()
            print(
                json.dumps(
                    {
                        "ok": True,
                        "provider": DEFAULT_PROVIDER_INSTANCE_ID,
                        "updated": changed,
                        "quota_source_updated": quota_changed,
                    },
                    ensure_ascii=False,
                )
            )
            return 0

        if args.cmd == "unregister":
            with T3Client() as t3:
                removed = t3.remove_herdr_provider()
                quota_removed = t3.remove_agy_quota_source()
            print(json.dumps({"ok": True, "removed": removed, "quota_source_removed": quota_removed}, ensure_ascii=False))
            return 0

        if args.cmd == "status":
            core_ok = False
            core_name = ""
            try:
                hello = core.hello()
                core_ok = True
                core_name = str((hello.get("core") or {}).get("name") or "")
            except CoreError as exc:
                core_name = str(exc)

            t3_ok = False
            provider_registered = False
            t3_err = None
            try:
                with T3Client() as t3:
                    settings = t3.get_settings()
                    t3_ok = True
                    provider_registered = DEFAULT_PROVIDER_INSTANCE_ID in (settings.get("providerInstances") or {})
            except T3RpcError as exc:
                t3_err = str(exc)

            synced_count = sum(1 for b in registry.list_all() if b.synced and b.t3_thread_id)
            out = {
                "version": __version__,
                "core_ok": core_ok,
                "core_name": core_name,
                "t3_ok": t3_ok,
                "t3_error": t3_err,
                "provider_registered": provider_registered,
                "synced_sessions": synced_count,
            }
            if args.as_json:
                print(json.dumps(out, ensure_ascii=False, indent=2))
            else:
                print(f"herdr-t3-sync {__version__}")
                print(f"  Herdr Core:       {'正常 (' + core_name + ')' if core_ok else '不可达 (' + core_name + ')'}")
                print(f"  T3 Server:        {'正常' if t3_ok else '不可达 (' + str(t3_err) + ')'}")
                print(f"  Herdr ACP 接入器: {'已注册' if provider_registered else '未注册'}")
                print(f"  已接入 T3 会话数: {synced_count}")
            return 0 if (core_ok and t3_ok) else 1

        if args.cmd == "list":
            sessions = collect_herdr_sessions(core, registry)
            if args.as_json:
                print(json.dumps({"ok": True, "sessions": sessions}, ensure_ascii=False))
            else:
                for s in sessions:
                    mark = "[已接入T3]" if s["synced"] else "[未接入]  "
                    grp = f"{s['group_path']} / " if s["group_path"] else ""
                    print(f"{mark} {s['address']:<5} {grp}{s['project_name']} · {s['title']} ({s['provider_label']} / {s['status_label']})")
            return 0

        if args.cmd == "attach":
            with T3Client() as t3:
                res = attach_terminal_to_t3(
                    core,
                    registry,
                    t3,
                    args.terminal,
                    project_name_override=args.project_name,
                    title_override=args.title,
                    cwd_override=args.cwd,
                )
            if args.as_json:
                print(json.dumps(res, ensure_ascii=False))
            else:
                print(f"已接入 T3: {res['address']} -> {res['t3_thread_id']}")
            return 0

        if args.cmd == "attach-project":
            with T3Client() as t3:
                res = attach_project_to_t3(
                    core,
                    registry,
                    t3,
                    args.folder,
                    project_name_override=args.project_name,
                    sync_all=args.sync_all,
                )
            if args.as_json:
                print(json.dumps(res, ensure_ascii=False))
            else:
                if res.get("mode") == "all":
                    print(f"已同步项目 {res['project_name']} 的全部 {res['count']} 个在线会话到 T3")
                else:
                    print(f"已将项目入口接入 T3: {res.get('title')} -> {res.get('t3_thread_id')}（手机端可用 /sessions 与 /resume 切换同目录会话）")
            return 0

        if args.cmd == "detach":
            t3_ctx = T3Client() if args.archive else None
            try:
                if t3_ctx is not None:
                    t3_ctx.connect()
                res = detach_terminal_from_t3(core, registry, t3_ctx, args.terminal, archive=args.archive)
            finally:
                if t3_ctx is not None:
                    t3_ctx.close()
            if args.as_json:
                print(json.dumps(res, ensure_ascii=False))
            else:
                print(f"已取消 T3 接入: {res['address']}")
            return 0

        if args.cmd == "batch":
            to_attach = [a.strip() for a in args.attach.split(",") if a.strip()]
            to_detach = [a.strip() for a in args.detach.split(",") if a.strip()]
            attached: list[dict[str, Any]] = []
            detached: list[dict[str, Any]] = []
            errors: list[dict[str, str]] = []

            with T3Client() as t3:
                for addr in to_attach:
                    try:
                        attached.append(attach_terminal_to_t3(core, registry, t3, addr))
                    except Exception as exc:
                        errors.append({"address": addr, "action": "attach", "error": str(exc)})
                for addr in to_detach:
                    try:
                        detached.append(detach_terminal_from_t3(core, registry, t3, addr, archive=args.archive))
                    except Exception as exc:
                        errors.append({"address": addr, "action": "detach", "error": str(exc)})

            out = {"ok": len(errors) == 0, "attached": attached, "detached": detached, "errors": errors}
            if args.as_json:
                print(json.dumps(out, ensure_ascii=False))
            else:
                print(f"同步完成: 新接入 {len(attached)} 个, 取消 {len(detached)} 个, 失败 {len(errors)} 个")
                for err in errors:
                    print(f"  [失败] {err['address']} ({err['action']}): {err['error']}", file=sys.stderr)
            return 0 if not errors else 1

        return 0
    except (CoreError, T3RpcError) as exc:
        if getattr(args, "as_json", False):
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        else:
            print(f"错误: {exc}", file=sys.stderr)
        return 1
    finally:
        core.close()


if __name__ == "__main__":
    raise SystemExit(main())
