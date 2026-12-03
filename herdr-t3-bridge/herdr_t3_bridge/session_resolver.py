"""Exact PID-to-session transcript resolver & structured JSONL parser for Codex, Claude Code, and Antigravity."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .catalog import directory_key
from .config import DEFAULT_MACHINE, build_merged_path


UUID_RE = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.I)
SESSION_END_RE = re.compile(r"([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})$", re.I)
AGY_STREAM_RE = re.compile(
    r"Starting conversation update stream for ([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})",
    re.I,
)
ANSI_RE = re.compile(r"\x1b(?:\[[0-9;?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])")
SHELL_NAMES = frozenset({"bash", "sh", "zsh", "fish", "dash", "ksh", "ash"})


@dataclass(frozen=True)
class ResolvedSession:
    provider: str               # "codex" | "claude" | "antigravity" | "shell"
    native_session_id: str | None
    transcript_path: str | None


@dataclass(frozen=True)
class TranscriptEvent:
    kind: str                   # "user" | "assistant" | "thought" | "tool_call" | "tool_update"
    text: str = ""
    tool_id: str | None = None
    tool_name: str | None = None
    tool_status: str | None = None
    tool_input: str | None = None
    is_final: bool = True


@dataclass(frozen=True)
class DiskHistorySession:
    provider: str               # "codex" | "claude" | "antigravity"
    native_session_id: str
    transcript_path: str
    cwd: str
    title: str
    updated_at: str
    mtime: float


@dataclass(frozen=True)
class SessionUsage:
    provider: str
    requests: int
    uncached_input: int
    cache_read: int
    cache_write: int
    output: int
    total: int
    last_context: int | None = None
    context_window: int | None = None
    model: str | None = None
    cost_usd: float | None = None


@dataclass(frozen=True)
class QuotaWindow:
    window_id: str
    kind: str                       # "session" | "weekly" | "monthly" | "other"
    label: str                      # e.g. "5h 额度" | "周额度"
    used_percent: float             # 0..100
    resets_at_epoch: float | None = None
    window_minutes: int | None = None


@dataclass(frozen=True)
class ProviderQuota:
    provider: str                   # "codex" | "claude" | "antigravity" | ...
    display_name: str
    windows: tuple[QuotaWindow, ...]
    plan_type: str | None = None
    checked_at_epoch: float | None = None
    reset_credits_count: int | None = None
    source: str = ""


def _parse_iso_to_epoch(raw: Any) -> float | None:
    if isinstance(raw, (int, float)) and raw > 0:
        return float(raw)
    if not isinstance(raw, str) or not raw.strip():
        return None
    s = raw.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(s).timestamp()
    except ValueError:
        return None


def _label_for_quota_window(kind: str, window_minutes: int | None, raw_label: str = "") -> str:
    if window_minutes and window_minutes > 0:
        if 240 <= window_minutes <= 360:
            return "5h 额度"
        if 9000 <= window_minutes <= 11520:
            return "周额度"
        if window_minutes < 1440:
            hrs = window_minutes / 60.0
            return f"{int(hrs) if hrs.is_integer() else round(hrs, 1)}h 额度"
        days = round(window_minutes / 1440.0)
        return f"{days}天额度"
    k = (kind or "").lower()
    if k == "session":
        return "5h 额度"
    if k == "weekly":
        return "周额度"
    if k == "monthly":
        return "月额度"
    return raw_label.strip() or kind or "额度"


def format_quota_reset(resets_at_epoch: float | None, now_epoch: float | None = None) -> str:
    if resets_at_epoch is None or resets_at_epoch <= 0:
        return ""
    now_ts = now_epoch if now_epoch is not None else datetime.now(timezone.utc).timestamp()
    delta = resets_at_epoch - now_ts
    if delta <= 0:
        return "已到重置时间"
    now_local = datetime.fromtimestamp(now_ts, tz=timezone.utc).astimezone()
    reset_local = datetime.fromtimestamp(resets_at_epoch, tz=timezone.utc).astimezone()

    total_mins = max(1, int(round(delta / 60.0)))
    days, rem_mins = divmod(total_mins, 1440)
    hours, mins = divmod(rem_mins, 60)
    if days > 0:
        rel = f"约 {days} 天 {hours} 小时后" if hours > 0 else f"约 {days} 天后"
        stamp = reset_local.strftime("%m-%d %H:%M")
    elif hours > 0:
        rel = f"约 {hours} 小时 {mins} 分钟后" if mins > 0 else f"约 {hours} 小时后"
        if reset_local.date() == now_local.date():
            stamp = reset_local.strftime("%H:%M")
        else:
            stamp = f"明天 {reset_local.strftime('%H:%M')}"
    else:
        rel = f"约 {mins} 分钟后"
        stamp = reset_local.strftime("%H:%M")
    return f"{stamp}（{rel}）"


def _extract_codex_rollout_rate_limits(path: Path) -> ProviderQuota | None:
    best_rl: dict[str, Any] | None = None
    best_ts: float | None = None
    try:
        with path.open("r", encoding="utf-8", errors="ignore") as fh:
            for line in fh:
                if '"rate_limits"' not in line:
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                payload = obj.get("payload")
                if not isinstance(payload, dict):
                    continue
                rl = payload.get("rate_limits")
                if not isinstance(rl, dict):
                    continue
                if not isinstance(rl.get("primary"), dict) and not isinstance(rl.get("secondary"), dict):
                    continue
                best_rl = rl
                best_ts = _parse_iso_to_epoch(obj.get("timestamp")) or best_ts
    except OSError:
        return None

    if not best_rl:
        return None
    if best_ts is None:
        try:
            best_ts = path.stat().st_mtime
        except OSError:
            best_ts = None

    windows: list[QuotaWindow] = []
    for wid, default_kind in (("primary", "session"), ("secondary", "weekly")):
        raw = best_rl.get(wid)
        if not isinstance(raw, dict):
            continue
        used = raw.get("used_percent")
        if used is None:
            continue
        try:
            used_pct = max(0.0, min(100.0, float(used)))
        except (TypeError, ValueError):
            continue
        win_mins = _int_val(raw, "window_minutes") or None
        kind = default_kind
        if win_mins:
            if win_mins <= 720:
                kind = "session"
            elif win_mins >= 7200:
                kind = "weekly"
        resets_at = _parse_iso_to_epoch(raw.get("resets_at"))
        windows.append(
            QuotaWindow(
                window_id=wid,
                kind=kind,
                label=_label_for_quota_window(kind, win_mins),
                used_percent=used_pct,
                resets_at_epoch=resets_at,
                window_minutes=win_mins,
            )
        )

    if not windows:
        return None
    plan = str(best_rl.get("plan_type") or "").strip() or None
    return ProviderQuota(
        provider="codex",
        display_name="Codex",
        windows=tuple(windows),
        plan_type=plan,
        checked_at_epoch=best_ts,
        source="rollout",
    )


def read_codex_rate_limits(
    transcript_path: str | None = None,
    codex_home: Path | None = None,
) -> ProviderQuota | None:
    """Read the freshest Codex 5h & weekly rate limits from local rollout JSONL."""
    candidates: list[Path] = []
    seen: set[str] = set()
    if transcript_path and os.path.isfile(transcript_path):
        p = Path(transcript_path)
        candidates.append(p)
        seen.add(str(p))

    base = (codex_home or Path(os.path.expanduser("~/.codex"))) / "sessions"
    if base.is_dir():
        try:
            rollouts = list(base.rglob("rollout-*.jsonl"))
            rollouts.sort(key=lambda f: f.stat().st_mtime, reverse=True)
            for f in rollouts[:6]:
                if str(f) not in seen:
                    candidates.append(f)
                    seen.add(str(f))
        except OSError:
            pass

    freshest: ProviderQuota | None = None
    for cand in candidates:
        q = _extract_codex_rollout_rate_limits(cand)
        if q is None:
            continue
        if freshest is None or (q.checked_at_epoch or 0.0) > (freshest.checked_at_epoch or 0.0):
            freshest = q
    return freshest


def parse_t3_config_quotas(config: dict[str, Any] | None) -> list[ProviderQuota]:
    """Parse 5h/weekly quota windows from T3 `server.getConfig` payload."""
    if not isinstance(config, dict):
        return []
    provider_map = {
        "codex": ("codex", "Codex"),
        "claudeAgent": ("claude", "Claude Code"),
        "claude": ("claude", "Claude Code"),
        "antigravity": ("antigravity", "Antigravity"),
    }
    out: list[ProviderQuota] = []

    for prov in config.get("providers") or []:
        if not isinstance(prov, dict):
            continue
        ul = prov.get("usageLimits")
        if not isinstance(ul, dict):
            continue
        raw_windows = ul.get("windows")
        if not isinstance(raw_windows, list) or not raw_windows:
            continue

        inst_id = str(prov.get("instanceId") or prov.get("provider") or "").strip()
        disp = str(prov.get("displayName") or inst_id or "Provider").strip()
        norm_key, norm_disp = provider_map.get(inst_id, (inst_id.lower() or "other", disp))

        windows: list[QuotaWindow] = []
        for w in raw_windows:
            if not isinstance(w, dict):
                continue
            used = w.get("usedPercent")
            if used is None:
                continue
            try:
                used_pct = max(0.0, min(100.0, float(used)))
            except (TypeError, ValueError):
                continue
            kind = str(w.get("kind") or "other")
            win_mins = _int_val(w, "windowDurationMins") or None
            windows.append(
                QuotaWindow(
                    window_id=str(w.get("id") or kind),
                    kind=kind,
                    label=_label_for_quota_window(kind, win_mins, str(w.get("label") or "")),
                    used_percent=used_pct,
                    resets_at_epoch=_parse_iso_to_epoch(w.get("resetsAt")),
                    window_minutes=win_mins,
                )
            )
        if not windows:
            continue

        rc = ul.get("resetCredits")
        rc_count = _int_val(rc, "availableCount") if isinstance(rc, dict) else 0
        out.append(
            ProviderQuota(
                provider=norm_key,
                display_name=norm_disp,
                windows=tuple(windows),
                checked_at_epoch=_parse_iso_to_epoch(ul.get("checkedAt")),
                reset_credits_count=rc_count if rc_count > 0 else None,
                source="t3",
            )
        )

    # Also include any configured external usageLimitSources (e.g. cliproxy / http quota hubs)
    for src in config.get("usageLimitSources") or []:
        if not isinstance(src, dict):
            continue
        src_checked = _parse_iso_to_epoch(src.get("checkedAt"))
        for acc in src.get("quotaAccounts") or []:
            if not isinstance(acc, dict):
                continue
            raw_windows = acc.get("windows")
            if not isinstance(raw_windows, list) or not raw_windows:
                continue
            windows = []
            for w in raw_windows:
                if not isinstance(w, dict) or w.get("usedPercent") is None:
                    continue
                try:
                    used_pct = max(0.0, min(100.0, float(w["usedPercent"])))
                except (TypeError, ValueError):
                    continue
                kind = str(w.get("kind") or "other")
                windows.append(
                    QuotaWindow(
                        window_id=str(w.get("id") or kind),
                        kind=kind,
                        label=_label_for_quota_window(kind, None, str(w.get("label") or "")),
                        used_percent=used_pct,
                        resets_at_epoch=_parse_iso_to_epoch(w.get("resetsAt")),
                    )
                )
            if windows:
                inst = str(acc.get("providerInstanceId") or "").strip()
                norm_key = provider_map.get(inst, (inst.lower() or "other", ""))[0]
                out.append(
                    ProviderQuota(
                        provider=norm_key,
                        display_name=str(acc.get("label") or src.get("label") or "外部额度源"),
                        windows=tuple(windows),
                        checked_at_epoch=src_checked,
                        source="t3-source",
                    )
                )

    return out


def merge_provider_quotas(
    t3_quotas: list[ProviderQuota],
    codex_local: ProviderQuota | None,
) -> list[ProviderQuota]:
    """Merge T3 provider quotas with local Codex rollout rate limits, keeping the freshest windows."""
    result: list[ProviderQuota] = []
    merged_codex = False
    for q in t3_quotas:
        if q.provider == "codex" and codex_local is not None and not merged_codex:
            merged_codex = True
            t3_ts = q.checked_at_epoch or 0.0
            loc_ts = codex_local.checked_at_epoch or 0.0
            fresher = codex_local if loc_ts > t3_ts else q
            result.append(
                ProviderQuota(
                    provider="codex",
                    display_name="Codex",
                    windows=fresher.windows,
                    plan_type=codex_local.plan_type or q.plan_type,
                    checked_at_epoch=max(t3_ts, loc_ts) or None,
                    reset_credits_count=q.reset_credits_count or codex_local.reset_credits_count,
                    source="merged",
                )
            )
        else:
            result.append(q)
    if codex_local is not None and not merged_codex:
        result.append(codex_local)
    return result


def format_token_count(n: int | None) -> str:
    if n is None:
        return "-"
    if n >= 1_000_000:
        return f"{n / 1_000_000:.2f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}K"
    return str(n)


def _int_val(d: dict[str, Any] | None, key: str) -> int:
    if not isinstance(d, dict):
        return 0
    try:
        return max(0, int(d.get(key) or 0))
    except (TypeError, ValueError):
        return 0


def compute_session_usage(provider: str, transcript_path: str | None) -> SessionUsage | None:
    """Compute accurate per-session token & context usage from local Codex/Claude/Antigravity JSONL."""
    if not transcript_path or not os.path.isfile(transcript_path):
        return None

    try:
        if provider == "codex":
            by_resp: dict[str, dict[str, int]] = {}
            fallback_total: dict[str, int] | None = None
            last_usage: dict[str, int] | None = None
            prev_tc_total = 0
            tc_reqs = 0
            ctx_win: int | None = None
            model: str | None = None
            with open(transcript_path, "r", encoding="utf-8", errors="replace") as fh:
                for raw in fh:
                    raw = raw.strip()
                    if not raw:
                        continue
                    try:
                        obj = json.loads(raw)
                    except ValueError:
                        continue
                    t = obj.get("type")
                    p = obj.get("payload")
                    if not isinstance(p, dict):
                        continue
                    if t == "session_meta" and p.get("context_window"):
                        ctx_win = _int_val(p, "context_window") or ctx_win
                    elif t == "turn_context":
                        if isinstance(p.get("model"), str) and p["model"]:
                            model = p["model"]
                    elif t == "token_usage_record":
                        u = p.get("usage")
                        if isinstance(u, dict):
                            rid = str(p.get("response_id") or f"idx-{len(by_resp)}")
                            by_resp[rid] = {
                                "input": _int_val(u, "input_tokens"),
                                "cached": _int_val(u, "cached_input_tokens"),
                                "write": _int_val(u, "cache_write_input_tokens"),
                                "output": _int_val(u, "output_tokens"),
                            }
                            last_usage = by_resp[rid]
                    elif t == "event_msg" and p.get("type") == "token_count":
                        info = p.get("info")
                        if isinstance(info, dict):
                            if info.get("model_context_window"):
                                ctx_win = _int_val(info, "model_context_window") or ctx_win
                            tot = info.get("total_token_usage")
                            if isinstance(tot, dict):
                                cur_in = _int_val(tot, "input_tokens")
                                cur_cached = _int_val(tot, "cached_input_tokens")
                                cur_write = _int_val(tot, "cache_write_input_tokens") or _int_val(tot, "cache_creation_tokens")
                                cur_out = _int_val(tot, "output_tokens")
                                cur_tot = _int_val(tot, "total_tokens") or (cur_in + cur_out)
                                if cur_tot > prev_tc_total:
                                    tc_reqs += 1
                                    prev_tc_total = cur_tot
                                fallback_total = {
                                    "input": cur_in,
                                    "cached": cur_cached,
                                    "write": cur_write,
                                    "output": cur_out,
                                }
                            lu = info.get("last_token_usage")
                            if isinstance(lu, dict):
                                last_usage = {
                                    "input": _int_val(lu, "input_tokens"),
                                    "cached": _int_val(lu, "cached_input_tokens"),
                                    "write": _int_val(lu, "cache_write_input_tokens"),
                                    "output": _int_val(lu, "output_tokens"),
                                }

            if by_resp:
                raw_in = sum(v["input"] for v in by_resp.values())
                cached = sum(v["cached"] for v in by_resp.values())
                cwrite = sum(v["write"] for v in by_resp.values())
                out_t = sum(v["output"] for v in by_resp.values())
                uncached = max(0, raw_in - cached)
                reqs = len(by_resp)
            elif fallback_total:
                raw_in = fallback_total["input"]
                cached = fallback_total["cached"]
                cwrite = fallback_total["write"]
                out_t = fallback_total["output"]
                uncached = max(0, raw_in - cached)
                reqs = tc_reqs if tc_reqs > 0 else (1 if (raw_in or out_t) else 0)
            else:
                return None

            last_ctx = last_usage["input"] if last_usage else None
            return SessionUsage(
                provider="codex",
                requests=reqs,
                uncached_input=uncached,
                cache_read=cached,
                cache_write=cwrite,
                output=out_t,
                total=uncached + cached + cwrite + out_t,
                last_context=last_ctx,
                context_window=ctx_win,
                model=model,
            )

        if provider == "claude":
            by_msg: dict[str, dict[str, int]] = {}
            last_ctx: int | None = None
            model = None
            cost_usd: float | None = None
            with open(transcript_path, "r", encoding="utf-8", errors="replace") as fh:
                for raw in fh:
                    raw = raw.strip()
                    if not raw:
                        continue
                    try:
                        obj = json.loads(raw)
                    except ValueError:
                        continue
                    t = obj.get("type")
                    if t == "cost-state" and isinstance(obj.get("totalCostUSD"), (int, float)):
                        cost_usd = float(obj["totalCostUSD"])
                    elif t == "assistant":
                        msg = obj.get("message")
                        if not isinstance(msg, dict):
                            continue
                        if isinstance(msg.get("model"), str) and msg["model"]:
                            model = msg["model"]
                        u = msg.get("usage")
                        if isinstance(u, dict):
                            mid = str(msg.get("id") or obj.get("uuid") or f"idx-{len(by_msg)}")
                            entry = {
                                "uncached": _int_val(u, "input_tokens"),
                                "cached": _int_val(u, "cache_read_input_tokens"),
                                "write": _int_val(u, "cache_creation_input_tokens"),
                                "output": _int_val(u, "output_tokens"),
                            }
                            by_msg[mid] = entry
                            last_ctx = entry["uncached"] + entry["cached"] + entry["write"]
            if not by_msg:
                return None
            uncached = sum(v["uncached"] for v in by_msg.values())
            cached = sum(v["cached"] for v in by_msg.values())
            cwrite = sum(v["write"] for v in by_msg.values())
            out_t = sum(v["output"] for v in by_msg.values())
            return SessionUsage(
                provider="claude",
                requests=len(by_msg),
                uncached_input=uncached,
                cache_read=cached,
                cache_write=cwrite,
                output=out_t,
                total=uncached + cached + cwrite + out_t,
                last_context=last_ctx,
                model=model,
                cost_usd=cost_usd,
            )

        if provider == "antigravity":
            reqs = 0
            uncached = 0
            cached = 0
            out_t = 0
            last_ctx = None
            model = None
            with open(transcript_path, "r", encoding="utf-8", errors="replace") as fh:
                for raw in fh:
                    raw = raw.strip()
                    if not raw:
                        continue
                    try:
                        obj = json.loads(raw)
                    except ValueError:
                        continue
                    if obj.get("type") != "PLANNER_RESPONSE":
                        continue
                    in_tok = _int_val(obj, "input_tokens")
                    cr_tok = _int_val(obj, "cache_read_tokens")
                    out_tok = _int_val(obj, "output_tokens")
                    if in_tok or cr_tok or out_tok:
                        reqs += 1
                        uncached += in_tok
                        cached += cr_tok
                        out_t += out_tok
                        last_ctx = in_tok + cr_tok
                    if isinstance(obj.get("model"), str) and obj["model"]:
                        model = obj["model"]
            if reqs == 0:
                return None
            return SessionUsage(
                provider="antigravity",
                requests=reqs,
                uncached_input=uncached,
                cache_read=cached,
                cache_write=0,
                output=out_t,
                total=uncached + cached + out_t,
                last_context=last_ctx,
                model=model,
            )
    except OSError:
        return None
    return None


def strip_ansi(text: str) -> str:
    cleaned = ANSI_RE.sub("", text or "")
    cleaned = cleaned.replace("\r\n", "\n").replace("\r", "\n")
    return cleaned


def detect_provider_from_terminal(term: dict[str, Any]) -> str:
    """Identify provider (`codex` | `claude` | `antigravity` | `shell`) from Core terminal metadata."""
    candidates: list[str] = []
    status = term.get("status")
    if isinstance(status, dict) and isinstance(status.get("app"), str):
        candidates.append(status["app"])
    fg = term.get("foreground")
    if isinstance(fg, dict):
        if isinstance(fg.get("name"), str):
            candidates.append(fg["name"])
        for a in (fg.get("argv") or [])[:2]:
            if isinstance(a, str):
                candidates.append(a)
    for a in term.get("argv") or []:
        if isinstance(a, str):
            candidates.append(a)
    labels = term.get("labels") if isinstance(term.get("labels"), dict) else {}
    where = str(labels.get("where") or "")
    for part in where.split("/"):
        if part.strip():
            candidates.append(part.strip())

    for raw in candidates:
        base = os.path.basename(raw.strip().replace("\\", "/")).lower()
        if base in ("codex", "openai-codex") or base.startswith("codex-"):
            return "codex"
        if base in ("claude", "claude-code", "claudecode"):
            return "claude"
        if base in ("agy", "antigravity", "antigravity-cli"):
            return "antigravity"
    return "shell"


def _child_pids(pid: int, proc_root: Path = Path("/proc")) -> list[int]:
    children_file = proc_root / str(pid) / "task" / str(pid) / "children"
    if children_file.is_file():
        try:
            raw = children_file.read_text(encoding="utf-8", errors="ignore").strip()
            return [int(tok) for tok in raw.split() if tok.isdigit()]
        except OSError:
            pass
    out: list[int] = []
    try:
        for entry in proc_root.iterdir():
            if not entry.name.isdigit():
                continue
            try:
                st = (entry / "status").read_text(encoding="utf-8", errors="ignore")
                for ln in st.splitlines():
                    if ln.startswith("PPid:"):
                        if int(ln.split()[1]) == pid:
                            out.append(int(entry.name))
                        break
            except (OSError, ValueError):
                continue
    except OSError:
        pass
    return out


def _collect_pid_tree(root_pid: int, proc_root: Path = Path("/proc"), max_depth: int = 3) -> list[int]:
    seen: list[int] = []
    queue = [(root_pid, 0)]
    visited: set[int] = set()
    while queue:
        pid, depth = queue.pop(0)
        if pid <= 0 or pid in visited:
            continue
        visited.add(pid)
        seen.append(pid)
        if depth < max_depth:
            for child in _child_pids(pid, proc_root):
                queue.append((child, depth + 1))
    return seen


def _resolve_codex_by_pid(pids: list[int], proc_root: Path = Path("/proc")) -> tuple[str | None, str | None]:
    candidates: list[tuple[str, Path]] = []
    seen_paths: set[Path] = set()
    for pid in pids:
        fd_dir = proc_root / str(pid) / "fd"
        if not fd_dir.is_dir():
            continue
        try:
            for desc in fd_dir.iterdir():
                try:
                    target = desc.resolve(strict=True)
                except (OSError, RuntimeError):
                    continue
                if not target.name.startswith("rollout-") or target.suffix != ".jsonl" or target in seen_paths:
                    continue
                m = SESSION_END_RE.search(target.stem)
                if not m:
                    continue
                sid = m.group(1).lower()
                try:
                    with target.open("r", encoding="utf-8", errors="replace") as fh:
                        first = json.loads(fh.readline())
                    payload = first.get("payload") or {}
                    if first.get("type") == "session_meta" and str(payload.get("id", "")).lower() == sid:
                        seen_paths.add(target)
                        candidates.append((sid, target))
                except (OSError, ValueError):
                    continue
        except OSError:
            continue
    if len(candidates) == 1:
        return candidates[0][0], str(candidates[0][1])
    if len(candidates) > 1:
        candidates.sort(key=lambda item: item[1].stat().st_mtime, reverse=True)
        return candidates[0][0], str(candidates[0][1])
    return None, None


def _resolve_claude_by_pid(pids: list[int], cwd: str) -> tuple[str | None, str | None]:
    claude_bin = shutil.which("claude", path=build_merged_path())
    if not claude_bin:
        return None, None
    try:
        proc = subprocess.run(
            [claude_bin, "agents", "--json"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=6,
        )
    except (OSError, subprocess.SubprocessError):
        return None, None
    if proc.returncode != 0 or not proc.stdout.strip():
        return None, None
    try:
        parsed = json.loads(proc.stdout)
    except ValueError:
        return None, None
    entries = parsed if isinstance(parsed, list) else (parsed.get("agents") if isinstance(parsed, dict) else [])
    if not isinstance(entries, list):
        return None, None

    pid_set = set(pids)
    for item in entries:
        if not isinstance(item, dict):
            continue
        try:
            ipid = int(item.get("pid"))
        except (TypeError, ValueError):
            continue
        if ipid not in pid_set:
            continue
        sid = str(item.get("sessionId") or item.get("session_id") or "").strip().lower()
        if not sid:
            continue
        item_cwd = str(item.get("cwd") or cwd or "")
        tpath = find_claude_transcript(sid, item_cwd)
        return sid, tpath
    return None, None


def find_claude_transcript(session_id: str, cwd: str = "") -> str | None:
    sid = session_id.strip().lower()
    if not sid:
        return None
    proj_root = Path(os.path.expanduser("~/.claude/projects"))
    if not proj_root.is_dir():
        return None
    if cwd:
        encoded = re.sub(r"[^A-Za-z0-9-]", "-", cwd)
        direct = proj_root / encoded / f"{sid}.jsonl"
        if direct.is_file():
            return str(direct)
    try:
        for cand in proj_root.rglob(f"{sid}.jsonl"):
            if "subagents" not in cand.parts and cand.is_file():
                return str(cand)
    except OSError:
        pass
    return None


def _resolve_agy_by_pid(pids: list[int], proc_root: Path = Path("/proc")) -> tuple[str | None, str | None]:
    cli_logs: set[Path] = set()
    for pid in pids:
        fd_dir = proc_root / str(pid) / "fd"
        if not fd_dir.is_dir():
            continue
        try:
            for desc in fd_dir.iterdir():
                try:
                    resolved = desc.resolve(strict=True)
                except (OSError, RuntimeError):
                    continue
                if resolved.is_file() and resolved.name.startswith("cli-") and resolved.suffix == ".log":
                    cli_logs.add(resolved)
        except OSError:
            continue
        if cli_logs:
            break
    if len(cli_logs) != 1:
        return None, None
    cli_log = next(iter(cli_logs))
    agy_home = Path(os.path.expanduser("~/.gemini/antigravity-cli"))
    for parent in cli_log.parents:
        if (parent / "brain").is_dir():
            agy_home = parent
            break

    stream_ids: list[str] = []
    try:
        with cli_log.open("r", encoding="utf-8", errors="ignore") as fh:
            for ln in fh:
                if "Starting conversation update stream for " not in ln:
                    continue
                m = AGY_STREAM_RE.search(ln)
                if m:
                    cid = m.group(1).lower()
                    if not stream_ids or stream_ids[-1] != cid:
                        stream_ids.append(cid)
    except OSError:
        return None, None
    for cid in reversed(stream_ids):
        transcript = agy_home / "brain" / cid / ".system_generated" / "logs" / "transcript.jsonl"
        if transcript.is_file():
            return cid, str(transcript)
    return (stream_ids[-1], None) if stream_ids else (None, None)


def find_transcript_by_id(provider: str, session_id: str, cwd: str = "") -> str | None:
    sid = (session_id or "").strip().lower()
    if not sid:
        return None
    if provider == "codex":
        base = Path(os.path.expanduser("~/.codex"))
        for sub in ("sessions", "archived_sessions"):
            root = base / sub
            if not root.is_dir():
                continue
            try:
                matches = list(root.rglob(f"rollout-*{sid}.jsonl"))
                if matches:
                    matches.sort(key=lambda p: p.stat().st_mtime, reverse=True)
                    return str(matches[0])
            except OSError:
                pass
    elif provider == "claude":
        return find_claude_transcript(sid, cwd)
    elif provider == "antigravity":
        cand = Path(os.path.expanduser("~/.gemini/antigravity-cli/brain")) / sid / ".system_generated" / "logs" / "transcript.jsonl"
        if cand.is_file():
            return str(cand)
    return None


def resolve_live_session(term: dict[str, Any], proc_root: Path = Path("/proc")) -> ResolvedSession:
    """Resolve provider, native session UUID, and transcript file path for a live Core terminal."""
    provider = detect_provider_from_terminal(term)
    fg = term.get("foreground") if isinstance(term.get("foreground"), dict) else {}
    pids: list[int] = []
    for raw_pid in (fg.get("pid"), term.get("pid")):
        if isinstance(raw_pid, int) and raw_pid > 0:
            for p in _collect_pid_tree(raw_pid, proc_root=proc_root):
                if p not in pids:
                    pids.append(p)

    cwd = str(term.get("cwd") or fg.get("cwd") or "")
    sid: str | None = None
    tpath: str | None = None

    if provider == "codex" and pids:
        sid, tpath = _resolve_codex_by_pid(pids, proc_root=proc_root)
    elif provider == "claude" and pids:
        sid, tpath = _resolve_claude_by_pid(pids, cwd)
    elif provider == "antigravity" and pids:
        sid, tpath = _resolve_agy_by_pid(pids, proc_root=proc_root)

    return ResolvedSession(provider=provider, native_session_id=sid, transcript_path=tpath)


def _extract_codex_events(obj: dict[str, Any]) -> list[TranscriptEvent]:
    if obj.get("type") != "response_item":
        return []
    payload = obj.get("payload")
    if not isinstance(payload, dict):
        return []
    ptype = payload.get("type")

    if ptype == "message":
        role = payload.get("role")
        if role not in ("user", "assistant"):
            return []
        texts: list[str] = []
        for item in payload.get("content") or []:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                t = item["text"].strip()
                if t:
                    texts.append(t)
        joined = "\n".join(texts).strip()
        if not joined:
            return []
        phase = str(payload.get("phase") or "").lower()
        is_final = role != "assistant" or phase != "commentary"
        return [TranscriptEvent(kind="user" if role == "user" else "assistant", text=joined, is_final=is_final)]

    if ptype == "reasoning":
        parts: list[str] = []
        for item in payload.get("summary") or []:
            if isinstance(item, dict) and isinstance(item.get("text"), str) and item["text"].strip():
                parts.append(item["text"].strip())
        if parts:
            return [TranscriptEvent(kind="thought", text="\n".join(parts))]
        return []

    if ptype in ("custom_tool_call", "function_call"):
        cid = str(payload.get("call_id") or payload.get("id") or "")
        name = str(payload.get("name") or "tool")
        raw_in = payload.get("input") if "input" in payload else payload.get("arguments")
        in_str = raw_in if isinstance(raw_in, str) else json.dumps(raw_in, ensure_ascii=False)[:400] if raw_in else ""
        return [TranscriptEvent(kind="tool_call", tool_id=cid or None, tool_name=name, tool_status="in_progress", tool_input=in_str[:400])]

    if ptype in ("custom_tool_call_output", "function_call_output"):
        cid = str(payload.get("call_id") or "")
        out = payload.get("output")
        out_str = out if isinstance(out, str) else json.dumps(out, ensure_ascii=False)[:600] if out else ""
        return [TranscriptEvent(kind="tool_update", tool_id=cid or None, tool_status="completed", text=out_str[:600])]

    return []


def _extract_claude_events(obj: dict[str, Any]) -> list[TranscriptEvent]:
    etype = obj.get("type")
    if etype not in ("user", "assistant"):
        return []
    msg = obj.get("message")
    if not isinstance(msg, dict):
        return []
    content = msg.get("content")
    out: list[TranscriptEvent] = []

    if isinstance(content, str):
        text = content.strip()
        if text:
            out.append(TranscriptEvent(kind="user" if etype == "user" else "assistant", text=text))
        return out

    if not isinstance(content, list):
        return []

    has_tool_use = any(isinstance(b, dict) and b.get("type") == "tool_use" for b in content)
    stop_reason = str(msg.get("stop_reason") or "").lower()
    asst_is_final = not has_tool_use and stop_reason != "tool_use"

    for block in content:
        if not isinstance(block, dict):
            continue
        btype = block.get("type")
        if btype == "text" and isinstance(block.get("text"), str) and block["text"].strip():
            out.append(
                TranscriptEvent(
                    kind="user" if etype == "user" else "assistant",
                    text=block["text"].strip(),
                    is_final=True if etype == "user" else asst_is_final,
                )
            )
        elif btype == "thinking" and isinstance(block.get("thinking"), str) and block["thinking"].strip():
            out.append(TranscriptEvent(kind="thought", text=block["thinking"].strip()))
        elif btype == "tool_use":
            cid = str(block.get("id") or "")
            name = str(block.get("name") or "tool")
            inp = block.get("input")
            in_str = json.dumps(inp, ensure_ascii=False)[:400] if inp is not None else ""
            out.append(TranscriptEvent(kind="tool_call", tool_id=cid or None, tool_name=name, tool_status="in_progress", tool_input=in_str))
        elif btype == "tool_result":
            cid = str(block.get("tool_use_id") or "")
            raw_c = block.get("content")
            res_str = raw_c if isinstance(raw_c, str) else json.dumps(raw_c, ensure_ascii=False)[:600] if raw_c else ""
            status = "failed" if block.get("is_error") else "completed"
            out.append(TranscriptEvent(kind="tool_update", tool_id=cid or None, tool_status=status, text=res_str[:600]))
    return out


_AGY_USER_REQ_RE = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.S | re.I)


def _clean_agy_user_input(raw: str) -> str:
    text = (raw or "").strip()
    m = _AGY_USER_REQ_RE.search(text)
    if m:
        return m.group(1).strip()
    return text


def _extract_agy_events(obj: dict[str, Any]) -> list[TranscriptEvent]:
    etype = str(obj.get("type") or "")
    out: list[TranscriptEvent] = []
    if etype == "USER_INPUT":
        text = _clean_agy_user_input(str(obj.get("content") or ""))
        if text:
            out.append(TranscriptEvent(kind="user", text=text))
    elif etype == "PLANNER_RESPONSE":
        thinking = str(obj.get("thinking") or "").strip()
        if thinking:
            out.append(TranscriptEvent(kind="thought", text=thinking))
        raw_tcs = [tc for tc in (obj.get("tool_calls") or []) if isinstance(tc, dict)]
        for tc in raw_tcs:
            cid = str(tc.get("id") or tc.get("call_id") or "")
            name = str(tc.get("name") or "tool")
            out.append(TranscriptEvent(kind="tool_call", tool_id=cid or None, tool_name=name, tool_status="completed"))
        for key in ("response", "content", "text", "output"):
            val = obj.get(key)
            if isinstance(val, str) and val.strip():
                out.append(TranscriptEvent(kind="assistant", text=val.strip(), is_final=len(raw_tcs) == 0))
                break
    return out


def parse_transcript_line(provider: str, line: str) -> list[TranscriptEvent]:
    raw = line.strip()
    if not raw:
        return []
    try:
        obj = json.loads(raw)
    except ValueError:
        return []
    if not isinstance(obj, dict):
        return []
    if provider == "codex":
        return _extract_codex_events(obj)
    if provider == "claude":
        return _extract_claude_events(obj)
    if provider == "antigravity":
        return _extract_agy_events(obj)
    return []


def read_transcript_events(
    provider: str,
    transcript_path: str | None,
    *,
    byte_offset: int = 0,
    max_events: int | None = None,
) -> tuple[list[TranscriptEvent], int]:
    """Read structured events from `transcript_path` starting at `byte_offset`.

    Returns `(events, new_byte_offset)`.
    """
    if not transcript_path or not os.path.isfile(transcript_path):
        return [], byte_offset
    events: list[TranscriptEvent] = []
    new_offset = byte_offset
    try:
        with open(transcript_path, "rb") as fh:
            if byte_offset > 0:
                fh.seek(byte_offset)
            while True:
                raw_line = fh.readline()
                if not raw_line:
                    break
                # Only advance offset past complete newline-terminated records
                if not raw_line.endswith(b"\n"):
                    break
                new_offset = fh.tell()
                text = raw_line.decode("utf-8", errors="replace")
                events.extend(parse_transcript_line(provider, text))
    except OSError:
        return [], byte_offset

    if max_events is not None and len(events) > max_events:
        events = events[-max_events:]
    return events, new_offset


def collapse_conversation_turns(events: list[TranscriptEvent]) -> list[TranscriptEvent]:
    """Keep user messages and collapse consecutive intermediate assistant updates to the final reply per turn."""
    convo = [e for e in events if e.kind in ("user", "assistant") and e.text.strip()]
    collapsed: list[TranscriptEvent] = []
    for ev in convo:
        if ev.kind == "assistant" and collapsed and collapsed[-1].kind == "assistant":
            collapsed[-1] = ev
        else:
            collapsed.append(ev)
    return collapsed


def read_conversation_turns(
    provider: str,
    transcript_path: str | None,
    *,
    byte_offset: int = 0,
    max_messages: int | None = None,
) -> tuple[list[TranscriptEvent], int]:
    """Read clean user/assistant conversation turns starting at `byte_offset`, ignoring tool-call noise."""
    if not transcript_path or not os.path.isfile(transcript_path):
        return [], byte_offset
    try:
        file_size = os.path.getsize(transcript_path)
    except OSError:
        return [], byte_offset
    eff_offset = 0 if byte_offset < 0 or byte_offset > file_size else byte_offset
    raw_events, new_offset = read_transcript_events(provider, transcript_path, byte_offset=eff_offset, max_events=None)
    turns = collapse_conversation_turns(raw_events)
    if max_messages is not None and len(turns) > max_messages:
        turns = turns[-max_messages:]
    return turns, new_offset


_UNC_OR_ABS_PATH_RE = re.compile(r'(?:\\\\[^\s"\']+|[A-Za-z]:\\[^\s"\']+|(?:/[\w.\-]+){2,})')


def _shorten_path_in_title(match: re.Match[str]) -> str:
    raw = match.group(0).replace("\\", "/").rstrip("/")
    return os.path.basename(raw) or raw


def extract_first_user_title(provider: str, transcript_path: str | None, max_chars: int = 36) -> str | None:
    """Derive a concise, human-readable title from the first user prompt in a transcript."""
    if not transcript_path or not os.path.isfile(transcript_path):
        return None
    try:
        with open(transcript_path, "r", encoding="utf-8", errors="replace") as fh:
            for _ in range(150):
                line = fh.readline()
                if not line:
                    break
                for ev in parse_transcript_line(provider, line):
                    if ev.kind != "user" or not ev.text.strip():
                        continue
                    text = ev.text.strip()
                    # Ignore injected system/environment blobs in Codex
                    if text.startswith("<environment_context>") or text.startswith("<permissions"):
                        continue
                    first_line = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
                    if not first_line:
                        continue
                    cleaned = _UNC_OR_ABS_PATH_RE.sub(_shorten_path_in_title, first_line)
                    cleaned = re.sub(r'["\'`“”‘’]+', "", cleaned)
                    cleaned = re.sub(r"\s+", " ", cleaned).strip()
                    if not cleaned:
                        continue
                    if len(cleaned) > max_chars:
                        return cleaned[: max_chars - 1].rstrip() + "…"
                    return cleaned
    except OSError:
        return None
    return None


def _mtime_iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _scan_codex_history(target_key: str, max_files: int = 120, limit: int = 15) -> list[DiskHistorySession]:
    base = Path(os.path.expanduser("~/.codex"))
    files: list[tuple[float, Path]] = []
    for sub in ("sessions", "archived_sessions"):
        root = base / sub
        if not root.is_dir():
            continue
        try:
            for p in root.rglob("rollout-*.jsonl"):
                try:
                    files.append((p.stat().st_mtime, p))
                except OSError:
                    continue
        except OSError:
            continue
    files.sort(key=lambda item: item[0], reverse=True)
    out: list[DiskHistorySession] = []
    seen_ids: set[str] = set()
    for mtime, path in files[:max_files]:
        if len(out) >= limit:
            break
        m = SESSION_END_RE.search(path.stem)
        if not m:
            continue
        sid = m.group(1).lower()
        if sid in seen_ids:
            continue
        try:
            with path.open("r", encoding="utf-8", errors="replace") as fh:
                first = json.loads(fh.readline())
        except (OSError, ValueError):
            continue
        if not isinstance(first, dict) or first.get("type") != "session_meta":
            continue
        payload = first.get("payload") or {}
        sess_cwd = str(payload.get("cwd") or "")
        if target_key and directory_key(DEFAULT_MACHINE, sess_cwd) != target_key:
            continue
        seen_ids.add(sid)
        title = extract_first_user_title("codex", str(path)) or f"Codex ({sid[:8]})"
        out.append(
            DiskHistorySession(
                provider="codex",
                native_session_id=sid,
                transcript_path=str(path),
                cwd=sess_cwd,
                title=title,
                updated_at=_mtime_iso(mtime),
                mtime=mtime,
            )
        )
    return out


def _scan_claude_history(cwd: str, limit: int = 15) -> list[DiskHistorySession]:
    proj_root = Path(os.path.expanduser("~/.claude/projects"))
    if not proj_root.is_dir():
        return []
    encoded = re.sub(r"[^A-Za-z0-9-]", "-", cwd) if cwd else ""
    dirs = [proj_root / encoded] if (encoded and (proj_root / encoded).is_dir()) else []
    if not cwd:
        dirs = [p for p in proj_root.iterdir() if p.is_dir()]

    files: list[tuple[float, Path]] = []
    for d in dirs:
        try:
            for p in d.glob("*.jsonl"):
                if p.is_file():
                    try:
                        files.append((p.stat().st_mtime, p))
                    except OSError:
                        continue
        except OSError:
            continue
    files.sort(key=lambda item: item[0], reverse=True)
    out: list[DiskHistorySession] = []
    for mtime, path in files[:limit]:
        sid = path.stem.lower()
        title = extract_first_user_title("claude", str(path)) or f"Claude Code ({sid[:8]})"
        out.append(
            DiskHistorySession(
                provider="claude",
                native_session_id=sid,
                transcript_path=str(path),
                cwd=cwd,
                title=title,
                updated_at=_mtime_iso(mtime),
                mtime=mtime,
            )
        )
    return out


def _scan_agy_history(cwd: str, target_key: str, limit: int = 10) -> list[DiskHistorySession]:
    brain_root = Path(os.path.expanduser("~/.gemini/antigravity-cli/brain"))
    if not brain_root.is_dir():
        return []
    files: list[tuple[float, str, Path]] = []
    try:
        for conv_dir in brain_root.iterdir():
            if not conv_dir.is_dir():
                continue
            tpath = conv_dir / ".system_generated" / "logs" / "transcript.jsonl"
            if tpath.is_file():
                try:
                    files.append((tpath.stat().st_mtime, conv_dir.name.lower(), tpath))
                except OSError:
                    continue
    except OSError:
        return []
    files.sort(key=lambda item: item[0], reverse=True)
    out: list[DiskHistorySession] = []
    for mtime, sid, tpath in files[:40]:
        if len(out) >= limit:
            break
        # Check if workspace path appears in early transcript records when filtering by cwd
        matched_cwd = ""
        if target_key:
            try:
                head = tpath.read_text(encoding="utf-8", errors="ignore")[:8192]
                ws_match = re.search(r"Workspace:\s*(/[^\s\r\n]+)", head)
                if ws_match:
                    matched_cwd = ws_match.group(1)
                if matched_cwd and directory_key(DEFAULT_MACHINE, matched_cwd) != target_key:
                    continue
                if not matched_cwd and cwd and cwd not in head:
                    continue
            except OSError:
                continue
        title = extract_first_user_title("antigravity", str(tpath)) or f"Antigravity ({sid[:8]})"
        out.append(
            DiskHistorySession(
                provider="antigravity",
                native_session_id=sid,
                transcript_path=str(tpath),
                cwd=matched_cwd or cwd,
                title=title,
                updated_at=_mtime_iso(mtime),
                mtime=mtime,
            )
        )
    return out


def list_disk_history_sessions(cwd: str, *, limit: int = 15) -> list[DiskHistorySession]:
    """List recent local Codex / Claude Code / Antigravity sessions for `cwd`, newest first."""
    clean_cwd = (cwd or "").strip()
    target_key = directory_key(DEFAULT_MACHINE, clean_cwd) if clean_cwd else ""
    items: list[DiskHistorySession] = []
    items.extend(_scan_codex_history(target_key, limit=limit))
    items.extend(_scan_claude_history(clean_cwd, limit=limit))
    items.extend(_scan_agy_history(clean_cwd, target_key, limit=limit))
    items.sort(key=lambda s: s.mtime, reverse=True)
    return items[:limit]


def screen_diff_text(before: str, after: str) -> str:
    """Compute clean incremental text added between two terminal screen snapshots."""
    b_lines = [ln.rstrip() for ln in strip_ansi(before).splitlines() if ln.strip()]
    a_lines = [ln.rstrip() for ln in strip_ansi(after).splitlines() if ln.strip()]
    if not a_lines:
        return ""
    if not b_lines:
        return "\n".join(a_lines[-40:])
    # Find longest suffix of b_lines that matches a prefix/subslice of a_lines
    anchor = b_lines[-1]
    for idx in range(len(a_lines) - 1, -1, -1):
        if a_lines[idx] == anchor:
            delta = a_lines[idx + 1 :]
            if delta:
                return "\n".join(delta)
            break
    # Fallback: lines in after that weren't in the tail of before
    tail_set = set(b_lines[-20:])
    delta = [ln for ln in a_lines if ln not in tail_set]
    return "\n".join(delta[-40:])
