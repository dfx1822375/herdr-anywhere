"""Antigravity CLI (`/usage`) quota collector, cache, and T3 HTTP `usageLimitSources` server."""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import pty
import re
import select
import signal
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from .config import build_merged_path
from .core_client import CoreClient, is_herdr_core_running
from .mirror_sync import PcToT3MirrorWatcher
from .session_resolver import ProviderQuota, QuotaWindow, strip_ansi

DEFAULT_QUOTA_PORT = 3774
DEFAULT_QUOTA_HOST = "127.0.0.1"
DEFAULT_CACHE_TTL_SEC = 300.0
DEFAULT_STATE_DIR = Path(os.path.expanduser("~/.local/state/herdr-t3-bridge"))
DEFAULT_CACHE_PATH = DEFAULT_STATE_DIR / "agy-quota-cache.json"
DEFAULT_PROBE_LOCK_PATH = DEFAULT_STATE_DIR / "agy-quota-probe.lock"
DEFAULT_PROBE_WORKSPACE = DEFAULT_STATE_DIR / "probe-workspace"

_GROUP_LABELS = {
    "GEMINI MODELS": ("agy-gemini", "Antigravity · Gemini"),
    "CLAUDE AND GPT MODELS": ("agy-claude-gpt", "Antigravity · Claude / GPT"),
}

_PCT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*%")
_REFRESH_RE = re.compile(
    r"Refreshes\s+in\s+(?:(\d+)\s*d)?\s*(?:(\d+)\s*h)?\s*(?:(\d+)\s*m)?\s*(?:(\d+)\s*s)?",
    re.I,
)
_ACCOUNT_RE = re.compile(r"Account:\s*([^\s]+)")
_PLAN_RE = re.compile(r"@[^\s]+\s*\(([^)]+)\)")


def _parse_refresh_seconds(line: str) -> int | None:
    m = _REFRESH_RE.search(line)
    if not m:
        return None
    days = int(m.group(1) or 0)
    hours = int(m.group(2) or 0)
    mins = int(m.group(3) or 0)
    secs = int(m.group(4) or 0)
    total = days * 86400 + hours * 3600 + mins * 60 + secs
    return total if total > 0 else None


def _epoch_to_iso_utc(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def parse_agy_usage_screen(raw_screen: str, *, now_epoch: float | None = None) -> dict[str, Any] | None:
    """Parse stripped or ANSI `agy /usage` TUI output into structured quota groups."""
    clean = strip_ansi(raw_screen or "")
    if "Models & Quota" not in clean and "Limit Remaining" not in clean:
        return None

    now_ts = now_epoch if now_epoch is not None else time.time()
    account = ""
    plan = ""
    m_acc = _ACCOUNT_RE.search(clean)
    if m_acc:
        account = m_acc.group(1).strip()
    m_plan = _PLAN_RE.search(clean)
    if m_plan:
        plan = m_plan.group(1).strip()

    lines = [ln.strip() for ln in clean.splitlines()]
    groups: list[dict[str, Any]] = []
    current_group: dict[str, Any] | None = None
    current_window: dict[str, Any] | None = None

    for ln in lines:
        if not ln:
            continue
        # Detect uppercase group headers (e.g. "GEMINI MODELS", "CLAUDE AND GPT MODELS")
        if (
            ln.isupper()
            and "MODELS" in ln
            and len(ln) <= 48
            and not ln.startswith("AI ")
        ):
            gid, label = _GROUP_LABELS.get(
                ln,
                (f"agy-{re.sub(r'[^a-z0-9]+', '-', ln.lower()).strip('-')}", f"Antigravity · {ln.title()}"),
            )
            current_group = {
                "id": gid,
                "raw_name": ln,
                "label": label,
                "models": "",
                "windows": [],
            }
            groups.append(current_group)
            current_window = None
            continue

        if current_group is None:
            continue

        if ln.startswith("Models within this group:"):
            current_group["models"] = ln.split(":", 1)[1].strip()
            continue

        low = ln.lower()
        if "weekly limit remaining" in low:
            current_window = {
                "id": "weekly",
                "kind": "weekly",
                "label": "周额度",
                "t3_label": "Weekly",
                "window_minutes": 10080,
                "remaining_percent": None,
                "used_percent": None,
                "resets_at_epoch": None,
                "resets_at": None,
            }
            current_group["windows"].append(current_window)
            continue

        if "five hour limit remaining" in low or "5-hour limit remaining" in low:
            current_window = {
                "id": "five_hour",
                "kind": "session",
                "label": "5h 额度",
                "t3_label": "5h",
                "window_minutes": 300,
                "remaining_percent": None,
                "used_percent": None,
                "resets_at_epoch": None,
                "resets_at": None,
            }
            current_group["windows"].append(current_window)
            continue

        if current_window is not None:
            if current_window["remaining_percent"] is None:
                mp = _PCT_RE.search(ln)
                if mp:
                    rem = max(0.0, min(100.0, float(mp.group(1))))
                    used = round(max(0.0, min(100.0, 100.0 - rem)), 2)
                    current_window["remaining_percent"] = round(rem, 2)
                    current_window["used_percent"] = used
                    continue
            if current_window["resets_at_epoch"] is None:
                delta_sec = _parse_refresh_seconds(ln)
                if delta_sec is not None:
                    reset_ts = now_ts + delta_sec
                    current_window["resets_at_epoch"] = round(reset_ts, 3)
                    current_window["resets_at"] = _epoch_to_iso_utc(reset_ts)
                    continue

    # Filter out incomplete windows and order 5h before weekly inside each group
    cleaned_groups: list[dict[str, Any]] = []
    for g in groups:
        valid_wins = [w for w in g["windows"] if w["used_percent"] is not None]
        if not valid_wins:
            continue
        valid_wins.sort(key=lambda w: 0 if w["kind"] == "session" else 1)
        g["windows"] = valid_wins
        cleaned_groups.append(g)

    if not cleaned_groups:
        return None

    return {
        "version": 1,
        "checked_at_epoch": round(now_ts, 3),
        "checked_at": _epoch_to_iso_utc(now_ts),
        "account": account,
        "plan": plan,
        "groups": cleaned_groups,
    }


def _find_agy_bin() -> str | None:
    merged = build_merged_path()
    for d in merged.split(os.pathsep):
        cand = os.path.join(d, "agy")
        if os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return None


def probe_agy_usage(
    *,
    timeout: float = 25.0,
    workspace_dir: Path | None = None,
) -> dict[str, Any] | None:
    """Spawn a short-lived internal Herdr Core `agy` terminal, run `/usage`, parse quota, and kill it cleanly."""
    agy_bin = _find_agy_bin()
    if not agy_bin:
        return None

    ws = workspace_dir or DEFAULT_PROBE_WORKSPACE
    ws.mkdir(parents=True, exist_ok=True)

    # Never auto-spawn `herdr-core` from systemd `herdr-quota.service`, because systemd
    # lacks Windows/WSL proxy env vars (`HTTP_PROXY`/`HTTPS_PROXY`). Wait until Herdr Desktop starts it.
    if not is_herdr_core_running():
        return None

    core = CoreClient(timeout=10.0, allow_autostart=False)
    addr: str | None = None
    try:
        res = core.terminal_run(
            argv=[agy_bin, "--log-file", "/dev/null"],
            cwd=str(ws),
            # No `herdr.space` / `herdr.tab` labels so Herdr Desktop never adopts or flashes a tab
            labels={"where": "herdr-quota-probe", "herdr.internal": "quota-probe"},
            keep=False,
            no_parent=True,
        )
        addr = str(res.get("address") or "").strip() or None
        if not addr:
            return None

        deadline = time.monotonic() + timeout
        trusted = False
        usage_sent = False
        usage_sent_at = 0.0

        while time.monotonic() < deadline:
            time.sleep(0.4)
            term = core.terminal_get(addr)
            if not term or term.get("state") != "live":
                break

            clean = strip_ansi(core.terminal_read(addr))

            # Answer one-time workspace trust dialog if present
            if not trusted and "Do you trust the contents of this project" in clean:
                core.terminal_keys(addr, ["enter"])
                trusted = True
                time.sleep(0.8)
                continue

            # Once TUI input bar is ready, send `/usage`
            if not usage_sent and (
                "? for shortcuts" in clean
                or "Auto mode:" in clean
                or ("Antigravity CLI" in clean and "auto ·" in clean)
            ):
                time.sleep(0.3)
                core.terminal_send(addr, "/usage")
                usage_sent = True
                usage_sent_at = time.monotonic()
                continue

            if usage_sent:
                parsed = parse_agy_usage_screen(clean)
                if parsed is not None:
                    # Wait briefly if only 1 group rendered so far, to let both groups paint
                    if len(parsed["groups"]) >= 2 or (time.monotonic() - usage_sent_at) >= 3.5:
                        return parsed
                    time.sleep(0.6)
                    parsed2 = parse_agy_usage_screen(strip_ansi(core.terminal_read(addr)))
                    if parsed2 is not None and len(parsed2["groups"]) >= len(parsed["groups"]):
                        return parsed2
                    return parsed
                if (time.monotonic() - usage_sent_at) > 10.0:
                    break

        return parse_agy_usage_screen(strip_ansi(core.terminal_read(addr)))
    except Exception:
        return None
    finally:
        if addr:
            try:
                core.call("terminal.kill", {"terminal": addr})
            except Exception:
                pass
        core.close()


def read_cached_agy_quota(cache_path: Path | None = None) -> dict[str, Any] | None:
    p = cache_path or DEFAULT_CACHE_PATH
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("groups"), list) and data["groups"]:
            return data
    except (OSError, ValueError):
        pass
    return None


def write_cached_agy_quota(snapshot: dict[str, Any], cache_path: Path | None = None) -> None:
    p = cache_path or DEFAULT_CACHE_PATH
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".agy-quota-", dir=str(p.parent), text=True)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(snapshot, fh, ensure_ascii=False, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, str(p))
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def get_agy_quota(
    *,
    max_age_sec: float = DEFAULT_CACHE_TTL_SEC,
    allow_refresh: bool = True,
    cache_path: Path | None = None,
) -> dict[str, Any] | None:
    """Return cached Antigravity quota, refreshing via isolated PTY probe when stale."""
    cp = cache_path or DEFAULT_CACHE_PATH
    cached = read_cached_agy_quota(cp)
    now = time.time()
    if cached is not None:
        age = now - float(cached.get("checked_at_epoch") or 0.0)
        if age <= max_age_sec or not allow_refresh:
            return cached

    if not allow_refresh:
        return cached

    DEFAULT_PROBE_LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(DEFAULT_PROBE_LOCK_PATH, "a+", encoding="utf-8") as lock_fh:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
        try:
            # Double-check after acquiring lock
            cached2 = read_cached_agy_quota(cp)
            if cached2 is not None and (time.time() - float(cached2.get("checked_at_epoch") or 0.0)) <= max_age_sec:
                return cached2
            fresh = probe_agy_usage()
            if fresh is not None:
                write_cached_agy_quota(fresh, cp)
                return fresh
            return cached2
        finally:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)


def to_t3_http_quota_response(snapshot: dict[str, Any] | None) -> dict[str, Any]:
    """Convert cached Antigravity snapshot to T3's `HttpQuotaResponse` (version 1) schema."""
    if not snapshot or not isinstance(snapshot.get("groups"), list):
        return {"version": 1, "accounts": []}

    accounts: list[dict[str, Any]] = []
    for g in snapshot["groups"]:
        windows: list[dict[str, Any]] = []
        for w in g.get("windows") or []:
            if w.get("used_percent") is None:
                continue
            item: dict[str, Any] = {
                "id": str(w.get("id") or w.get("kind") or "window"),
                "kind": str(w.get("kind") or "other"),
                "label": str(w.get("t3_label") or w.get("label") or "Quota"),
                "usedPercent": round(max(0.0, min(100.0, float(w["used_percent"]))), 2),
            }
            # T3 schema: resetsAt is optional IsoDateTime (MUST be omitted when absent, not null)
            if isinstance(w.get("resets_at"), str) and w["resets_at"].strip():
                item["resetsAt"] = w["resets_at"].strip()
            windows.append(item)
        if not windows:
            continue
        accounts.append({
            "id": str(g.get("id") or "agy"),
            "label": str(g.get("label") or "Antigravity"),
            "providerInstanceId": "antigravity",
            "windows": windows,
        })
    return {"version": 1, "accounts": accounts}


def agy_snapshot_to_provider_quotas(snapshot: dict[str, Any] | None) -> list[ProviderQuota]:
    """Convert cached Antigravity snapshot to `ProviderQuota` objects for `/status`."""
    if not snapshot or not isinstance(snapshot.get("groups"), list):
        return []
    plan = str(snapshot.get("plan") or "").strip() or None
    checked = float(snapshot.get("checked_at_epoch") or 0.0) or None
    out: list[ProviderQuota] = []
    for g in snapshot["groups"]:
        wins: list[QuotaWindow] = []
        for w in g.get("windows") or []:
            if w.get("used_percent") is None:
                continue
            wins.append(
                QuotaWindow(
                    window_id=str(w.get("id") or w.get("kind") or "window"),
                    kind=str(w.get("kind") or "other"),
                    label=str(w.get("label") or "额度"),
                    used_percent=max(0.0, min(100.0, float(w["used_percent"]))),
                    resets_at_epoch=float(w["resets_at_epoch"]) if w.get("resets_at_epoch") else None,
                    window_minutes=int(w["window_minutes"]) if w.get("window_minutes") else None,
                )
            )
        if wins:
            out.append(
                ProviderQuota(
                    provider="antigravity",
                    display_name=str(g.get("label") or "Antigravity"),
                    windows=tuple(wins),
                    plan_type=plan,
                    checked_at_epoch=checked,
                    source="agy-usage",
                )
            )
    return out


class _QuotaHttpState:
    def __init__(self, ttl_sec: float = DEFAULT_CACHE_TTL_SEC) -> None:
        self.ttl_sec = ttl_sec
        self._refresh_lock = threading.Lock()
        self._refreshing = False

    def trigger_background_refresh(self) -> None:
        with self._refresh_lock:
            if self._refreshing:
                return
            self._refreshing = True

        def _worker() -> None:
            try:
                get_agy_quota(max_age_sec=self.ttl_sec, allow_refresh=True)
            except Exception:
                pass
            finally:
                with self._refresh_lock:
                    self._refreshing = False

        threading.Thread(target=_worker, daemon=True).start()

    def get_http_payload(self, force_sync: bool = False) -> dict[str, Any]:
        cached = read_cached_agy_quota()
        now = time.time()
        if cached is None or force_sync:
            snap = get_agy_quota(max_age_sec=0.0 if force_sync else self.ttl_sec, allow_refresh=True)
            return to_t3_http_quota_response(snap)

        age = now - float(cached.get("checked_at_epoch") or 0.0)
        if age > self.ttl_sec:
            # Return cached immediately so T3's 10s HTTP client never times out, while refreshing in background
            self.trigger_background_refresh()
        return to_t3_http_quota_response(cached)


def serve_quota_http(host: str = DEFAULT_QUOTA_HOST, port: int = DEFAULT_QUOTA_PORT, ttl_sec: float = DEFAULT_CACHE_TTL_SEC) -> None:
    state = _QuotaHttpState(ttl_sec=ttl_sec)
    # Warm cache asynchronously on startup
    state.trigger_background_refresh()

    # Run lightweight PC-to-Phone conversation auto-mirror watcher in the same daemon process
    watcher = PcToT3MirrorWatcher(poll_interval=2.0, quiet_settle_sec=1.2)
    watcher_thread = threading.Thread(target=watcher.run_forever, name="pc-to-t3-mirror", daemon=True)
    watcher_thread.start()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, _fmt: str, *_args: Any) -> None:
            return

        def _send_json(self, code: int, obj: dict[str, Any]) -> None:
            raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path == "/health":
                self._send_json(200, {"ok": True})
                return
            if path in ("/quota", "/"):
                force = "refresh=1" in self.path
                payload = state.get_http_payload(force_sync=force)
                self._send_json(200, payload)
                return
            self._send_json(404, {"error": "not_found"})

    httpd = ThreadingHTTPServer((host, port), Handler)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        watcher.stop()
        httpd.server_close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="herdr-quota-server", description="Antigravity /usage quota collector & T3 HTTP source")
    parser.add_argument("--serve", action="store_true", help="Run loopback HTTP server for T3 usageLimitSources")
    parser.add_argument("--host", default=DEFAULT_QUOTA_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_QUOTA_PORT)
    parser.add_argument("--ttl", type=float, default=DEFAULT_CACHE_TTL_SEC)
    parser.add_argument("--refresh", action="store_true", help="Force a fresh probe and print T3 HttpQuotaResponse JSON")
    args = parser.parse_args(argv)

    if args.serve:
        serve_quota_http(host=args.host, port=args.port, ttl_sec=args.ttl)
        return 0

    snap = get_agy_quota(max_age_sec=0.0 if args.refresh else args.ttl, allow_refresh=True)
    print(json.dumps(to_t3_http_quota_response(snap), ensure_ascii=False, indent=2))
    return 0 if snap else 1


if __name__ == "__main__":
    raise SystemExit(main())
