from collections import Counter
from datetime import date, datetime, timedelta
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from urllib.parse import unquote, urlparse

HOME = Path.home()
APP = Path(__file__).resolve().parents[2]
DATA = APP / "data" / "cli-usage"
DATABASE = HOME / ".cli-manager" / "cli-manager.db"


def _discover_wsl_user_home():
    env_home = os.environ.get("HERDR_WSL_HOME", "").strip()
    if env_home:
        return Path(env_home)
    if os.name != "nt":
        return None
    try:
        res = subprocess.run(
            ["wsl.exe", "--", "sh", "-lc", 'printf "%s\\n%s" "${WSL_DISTRO_NAME:-}" "$HOME"'],
            capture_output=True,
            text=True,
            timeout=4,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        lines = [ln.strip() for ln in (res.stdout or "").splitlines() if ln.strip()]
        if res.returncode == 0 and len(lines) >= 2:
            distro, linux_home = lines[0], lines[1].lstrip("/")
            if distro and linux_home:
                return Path(f"\\\\wsl.localhost\\{distro}\\{linux_home.replace('/', os.sep)}")
    except (OSError, subprocess.SubprocessError):
        pass
    return None


WSL_USER_HOME = _discover_wsl_user_home()

UUID_RE = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.I)
SESSION_END_RE = re.compile(r"([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})$", re.I)
AGY_STREAM_RE = re.compile(
    r"^I\d{4}\s+\d{2}:\d{2}:\d{2}\.\d+\s+\d+\s+server\.go:\d+\]\s+"
    r"Starting conversation update stream for "
    r"([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})\s*$",
    re.I,
)
CODEX_TOKEN_KEYS = ("input_tokens", "output_tokens", "cached_input_tokens", "total_tokens")
CLAUDE_AGENTS_TIMEOUT_SEC = 10
PLAIN_SHELLS = frozenset({
    "sh", "bash", "zsh", "fish", "dash", "ksh", "csh", "tcsh",
    "pwsh", "powershell", "cmd", "nu", "elvish", "xonsh",
})
PROVIDER_LABELS = {
    "codex": "Codex",
    "claude": "Claude Code",
    "antigravity": "Antigravity",
}


def norm_source(source):
    raw = str(source or "").strip().lower()
    if raw in ("claude", "claude-code", "claude_code", "anthropic"):
        return "claude"
    if raw in ("antigravity", "antigravity-cli", "antigravity_cli", "agy"):
        return "antigravity"
    if raw.startswith("codex"):
        return "codex"
    return raw or "unknown"


def match_provider_token(value):
    if not value or not isinstance(value, str):
        return None
    normalized = value.strip().replace("\\", "/")
    if re.search(r"(?:^|/)claude/versions/[0-9][^/]*$", normalized, re.I):
        return "claude"
    name = normalized.rsplit("/", 1)[-1]
    name = re.sub(r"\.(?:exe|cmd|bat|ps1|js|mjs)$", "", name, flags=re.I)
    if re.match(r"^(?:codex|codex-[a-z0-9_.-]+)$", name, re.I):
        return "codex"
    if re.match(r"^(?:claude|claude[-_\s]?code)$", name, re.I):
        return "claude"
    if re.match(r"^(?:agy|antigravity(?:[-_\s]?cli)?)$", name, re.I):
        return "antigravity"
    return None


def parse_iso_ms(value):
    if not value or not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return int(dt.timestamp() * 1000)
    except (ValueError, TypeError, OverflowError):
        return None


def int_or_none(mapping, key):
    if not isinstance(mapping, dict) or key not in mapping or mapping[key] is None:
        return None
    try:
        return max(0, int(mapping[key]))
    except (ValueError, TypeError):
        return None


def load(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def save(path, payload):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=target.parent, delete=False) as stream:
        temporary = Path(stream.name)
        json.dump(payload, stream, ensure_ascii=False, separators=(",", ":"))
    try:
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


def sqlite_ro_uri(db_path):
    raw_str = str(db_path)
    if raw_str.startswith("\\\\"):
        unc_path = raw_str.lstrip("\\").replace("\\", "/")
        return f"file:////{unc_path}"
    return Path(db_path).as_uri()


def connect_readonly_sqlite(db_path, timeout=2):
    target = Path(db_path)
    if not target.is_file():
        raise FileNotFoundError(str(target))
    uri = sqlite_ro_uri(target)
    try:
        return sqlite3.connect(f"{uri}?mode=ro", uri=True, timeout=timeout)
    except sqlite3.OperationalError:
        return sqlite3.connect(f"{uri}?mode=ro&immutable=1", uri=True, timeout=timeout)


def default_roots(config=None):
    if config and "roots" in config:
        roots = config["roots"]
        return {
            "codex": [Path(p) for p in roots.get("codex", [])],
            "claude": [Path(p) for p in roots.get("claude", [])],
            "antigravity": [Path(p) for p in roots.get("antigravity", [])],
            "wsl_expected": bool(roots.get("wsl_expected", False)),
        }
    homes = []
    wsl_expected = os.name == "nt" and WSL_USER_HOME is not None
    if wsl_expected:
        homes.append((WSL_USER_HOME, True))
    homes.append((HOME, False))
    seen = set()
    unique_homes = []
    for base, is_wsl in homes:
        key = str(base).lower()
        if key not in seen:
            seen.add(key)
            unique_homes.append((base, is_wsl))
    return {
        "codex": [base / ".codex" for base, _ in unique_homes],
        "claude": [base / ".claude" for base, _ in unique_homes],
        "antigravity": [base / ".gemini" / "antigravity-cli" for base, _ in unique_homes],
        "wsl_expected": wsl_expected,
    }


def history(warnings, data_dir=DATA, db_path=DATABASE):
    cache = Path(data_dir) / "imported.json"
    stored = load(cache, {})
    try:
        with connect_readonly_sqlite(db_path, timeout=3) as conn:
            conn.execute("BEGIN")
            raw_rows = conn.execute("""
                SELECT v.timestamp_ms, v.source, v.session_id, v.project_path, COALESCE(v.model, ''),
                       v.input_tokens, v.output_tokens, v.cache_read_tokens, v.cache_creation_tokens, u.event_key
                FROM unified_usage_records v JOIN usage_records u ON u.record_id = v.request_id
                WHERE v.timestamp_ms > 0
                ORDER BY v.timestamp_ms
            """).fetchall()
            rows = []
            for row in raw_rows:
                stamp, src, sid, proj, model, in_t, out_t, cr_t, cw_t, ekey = row
                nsrc = norm_source(src)
                # Codex and Antigravity transcripts do not report cache creation tokens;
                # avoid turning legacy SQL COALESCE(..., 0) into a false known-zero.
                if nsrc in ("codex", "antigravity") and (cw_t is None or int(cw_t) == 0):
                    cw_val = None
                else:
                    cw_val = None if cw_t is None else max(0, int(cw_t))
                rows.append([
                    int(stamp), nsrc, sid or "", proj or "", model or "",
                    None if in_t is None else max(0, int(in_t)),
                    None if out_t is None else max(0, int(out_t)),
                    None if cr_t is None else max(0, int(cr_t)),
                    cw_val,
                    ekey or "",
                ])
            payload = {
                "rows": rows,
                "sizes": dict(conn.execute("""
                    SELECT file_path, file_size FROM request_log_sync WHERE source = 'codex'
                """)),
                "prices": {model.lower(): prices for model, *prices in conn.execute("""
                    SELECT model, input_per_1m, output_per_1m, cache_read_per_1m, cache_creation_per_1m
                    FROM model_prices
                """)},
            }
        if not stored or len(payload["rows"]) >= len(stored.get("rows", [])):
            if payload != stored:
                try:
                    save(cache, payload)
                except OSError:
                    warnings.append("本地导入快照未能保存")
            return payload
        warnings.append("来源库的历史记录减少，已使用上次导入快照")
    except (OSError, sqlite3.Error):
        if db_path and Path(db_path).exists():
            warnings.append("CLI-Manager 数据库暂不可读，已尝试使用本地导入快照")
    # Normalize any cached snapshot rows loaded from older versions.
    if stored.get("rows"):
        normalized = []
        for row in stored["rows"]:
            stamp, src, sid, proj, model, in_t, out_t, cr_t, cw_t, ekey = row
            nsrc = norm_source(src)
            if nsrc in ("codex", "antigravity") and (cw_t is None or int(cw_t) == 0):
                cw_t = None
            normalized.append([stamp, nsrc, sid or "", proj or "", model or "", in_t, out_t, cr_t, cw_t, ekey or ""])
        stored = {**stored, "rows": normalized}
    return stored


def parse_rollout(path, session):
    """Parse Codex rollout JSONL cumulative token_count deltas without reading prompt text."""
    rows = []
    cwd = model = ""
    previous = (0, 0, 0, 0)
    sid = (session or "").lower()
    with Path(path).open("rb") as stream:
        for line in stream:
            if not any(b'"' + kind + b'"' in line[:480] for kind in (b"session_meta", b"turn_context", b"token_count")):
                continue
            try:
                event = json.loads(line)
            except (ValueError, UnicodeError):
                continue
            payload = event.get("payload") or {}
            kind = event.get("type")
            if kind == "session_meta":
                cwd = payload.get("cwd") or cwd
                sid = str(payload.get("id") or sid).lower()
            elif kind == "turn_context":
                cwd = payload.get("cwd") or cwd
                model = payload.get("model") or model
            elif kind == "event_msg" and payload.get("type") == "token_count":
                counts = (payload.get("info") or {}).get("total_token_usage")
                if not isinstance(counts, dict):
                    continue
                current = tuple(int(counts.get(key) or 0) for key in CODEX_TOKEN_KEYS)
                if current[3] <= previous[3]:
                    continue
                delta = [max(a - b, 0) for a, b in zip(current, previous)]
                previous = current
                stamp = parse_iso_ms(event.get("timestamp"))
                if stamp is None:
                    continue
                uncached_in = max(delta[0] - delta[2], 0)
                out_tok = delta[1]
                cache_read = delta[2] if "cached_input_tokens" in counts else None
                cache_write = int_or_none(counts, "cache_creation_tokens")
                if any(v for v in (uncached_in, out_tok, cache_read, cache_write) if v):
                    # Preserve legacy event_key shape so imported CLI-Manager keys still match.
                    event_key = f"codex:{stamp}:{current[0]}:{current[2]}:{current[1]}:{current[3]}"
                    rows.append([stamp, "codex", sid, cwd, model, uncached_in, out_tok, cache_read, cache_write, event_key])
    return rows


def parse_claude_transcript(path, fallback_session="", only_session_id=None):
    """Parse Claude Code JSONL assistant usage, deduplicated by message.id, keeping cache fields separate."""
    by_msg = {}
    anon_seq = 0
    default_sid = (fallback_session or "").strip().lower()
    required_sid = only_session_id.strip().lower() if only_session_id else None
    with Path(path).open("rb") as stream:
        for raw_line in stream:
            if b'"assistant"' not in raw_line or b'"usage"' not in raw_line:
                continue
            try:
                event = json.loads(raw_line)
            except (ValueError, UnicodeError):
                continue
            if event.get("type") != "assistant":
                continue
            raw_sid = event.get("sessionId")
            sid = default_sid if raw_sid is None else str(raw_sid).strip().lower()
            if required_sid is not None and sid != required_sid:
                continue
            msg = event.get("message")
            if not isinstance(msg, dict):
                continue
            usage = msg.get("usage")
            if not isinstance(usage, dict):
                continue
            in_tok = int_or_none(usage, "input_tokens")
            out_tok = int_or_none(usage, "output_tokens")
            cache_read = int_or_none(usage, "cache_read_input_tokens")
            cache_write = int_or_none(usage, "cache_creation_input_tokens")
            if all(v is None for v in (in_tok, out_tok, cache_read, cache_write)):
                continue
            model = str(msg.get("model") or "")
            if model == "<synthetic>" and sum(v or 0 for v in (in_tok, out_tok, cache_read, cache_write)) == 0:
                continue
            stamp = parse_iso_ms(event.get("timestamp"))
            if stamp is None:
                continue
            cwd = str(event.get("cwd") or "")
            msg_id = str(msg.get("id") or "").strip()
            if msg_id:
                dedup_key = (sid, msg_id)
                event_key = f"claude:{sid}:{msg_id}"
            else:
                anon_seq += 1
                dedup_key = (sid, f"anon-{anon_seq}-{stamp}")
                event_key = f"claude:{sid}:anon:{stamp}:{anon_seq}"

            prev = by_msg.get(dedup_key)
            if prev is None:
                by_msg[dedup_key] = [stamp, "claude", sid, cwd, model, in_tok, out_tok, cache_read, cache_write, event_key]
            else:
                # Streaming / multi-block assistant lines share message.id; keep latest metadata
                # and final monotonic counters per field without double-summing.
                def merge_counter(old_v, new_v):
                    if new_v is None:
                        return old_v
                    if old_v is None:
                        return new_v
                    return max(old_v, new_v)

                by_msg[dedup_key] = [
                    max(prev[0], stamp),
                    "claude",
                    sid or prev[2],
                    cwd or prev[3],
                    model or prev[4],
                    merge_counter(prev[5], in_tok),
                    merge_counter(prev[6], out_tok),
                    merge_counter(prev[7], cache_read),
                    merge_counter(prev[8], cache_write),
                    event_key,
                ]
    return list(by_msg.values())


def decode_workspace_uri(uri):
    if not uri or not isinstance(uri, str):
        return ""
    raw = uri.strip()
    if not raw:
        return ""
    if raw.startswith("file://"):
        parsed = urlparse(raw)
        path_part = unquote(parsed.path or "")
        if re.match(r"^/[A-Za-z]:/", path_part):
            path_part = path_part[1:]
        if parsed.netloc and parsed.netloc not in ("", "localhost"):
            return f"//{parsed.netloc}{path_part}"
        return path_part.rstrip("/\\") or path_part
    if raw.startswith("/") or re.match(r"^[A-Za-z]:[\\/]", raw) or raw.startswith("\\\\"):
        return raw.rstrip("/\\") or raw
    return ""


def parse_workspace_uris(raw_value):
    """Extract verified workspace path from conversation_summaries.workspace_uris or return empty string."""
    if raw_value is None:
        return ""
    if isinstance(raw_value, bytes):
        try:
            text = raw_value.decode("utf-8")
            parsed_text = parse_workspace_uris(text)
            if parsed_text:
                return parsed_text
        except UnicodeDecodeError:
            pass
        matches = re.findall(rb"file://[^\x00-\x1f\"'<>\\\s]+", raw_value)
        if len(matches) == 1:
            return decode_workspace_uri(matches[0].decode("utf-8", errors="ignore"))
        return ""
    if isinstance(raw_value, str):
        stripped = raw_value.strip()
        if not stripped:
            return ""
        if stripped[0] in "[{\"':":
            try:
                loaded = json.loads(stripped)
                return parse_workspace_uris(loaded)
            except ValueError:
                pass
        return decode_workspace_uri(stripped)
    if isinstance(raw_value, list):
        decoded = [decode_workspace_uri(item) for item in raw_value if isinstance(item, str)]
        decoded = [item for item in decoded if item]
        return decoded[0] if decoded else ""
    if isinstance(raw_value, dict):
        for key in ("workspace_uris", "uris", "uri", "cwd", "path"):
            if key in raw_value:
                found = parse_workspace_uris(raw_value[key])
                if found:
                    return found
    return ""


def load_agy_summaries_meta(agy_home):
    """Read conversation_summaries.db read-only to recover verified cwd and root/subagent flags."""
    base = Path(agy_home)
    candidates = [
        base / "conversation_summaries.db",
        base / "conversations" / "conversation_summaries.db",
        base / "brain" / "conversation_summaries.db",
    ]
    meta = {}
    db_loaded = False
    for db_path in candidates:
        try:
            if not db_path.is_file():
                continue
            with connect_readonly_sqlite(db_path, timeout=2) as conn:
                cols = {row[1] for row in conn.execute("PRAGMA table_info(conversation_summaries)").fetchall()}
                if "conversation_id" not in cols:
                    continue
                select_cols = ["conversation_id"]
                select_cols.append("workspace_uris" if "workspace_uris" in cols else "NULL")
                select_cols.append("parent_conversation_id" if "parent_conversation_id" in cols else "NULL")
                select_cols.append("nesting_depth" if "nesting_depth" in cols else "NULL")
                has_hierarchy = ("parent_conversation_id" in cols) or ("nesting_depth" in cols)
                query = f"SELECT {', '.join(select_cols)} FROM conversation_summaries"
                for cid, uris, parent_id, depth in conn.execute(query).fetchall():
                    if not cid:
                        continue
                    cid_low = str(cid).strip().lower()
                    has_parent = bool(parent_id and str(parent_id).strip())
                    nested = False
                    if depth is not None and str(depth).strip() != "":
                        try:
                            nested = int(depth) > 0
                        except ValueError:
                            nested = True
                    is_sub = has_parent or nested
                    meta[cid_low] = {
                        "cwd": parse_workspace_uris(uris),
                        "is_subagent": is_sub,
                        "verified_root": has_hierarchy and not is_sub,
                    }
                db_loaded = True
                break
        except (OSError, sqlite3.Error):
            continue
    return meta, db_loaded


def parse_agy_transcript(path, conversation_id, cwd=""):
    """Parse Antigravity 1.5.18 transcript.jsonl PLANNER_RESPONSE counters.
    Verified on local evidence: input_tokens is reported separately from cache_read_tokens
    (cache_read_tokens exceeds input_tokens in 277/345 rows), so never subtract cache_read_tokens.
    cache_creation_tokens is None when absent so UI surfaces it as unavailable rather than 0.
    """
    by_step = {}
    seq = 0
    cid = (conversation_id or "").strip().lower()
    with Path(path).open("rb") as stream:
        for raw_line in stream:
            if b'"PLANNER_RESPONSE"' not in raw_line:
                continue
            try:
                event = json.loads(raw_line)
            except (ValueError, UnicodeError):
                continue
            if event.get("type") != "PLANNER_RESPONSE":
                continue
            status = event.get("status")
            if status is not None and str(status).upper() != "DONE":
                continue
            in_tok = int_or_none(event, "input_tokens")
            out_tok = int_or_none(event, "output_tokens")
            cache_read = int_or_none(event, "cache_read_tokens")
            cache_write = int_or_none(event, "cache_creation_tokens")
            if all(v is None for v in (in_tok, out_tok, cache_read, cache_write)):
                continue
            stamp = parse_iso_ms(event.get("created_at") or event.get("timestamp"))
            if stamp is None:
                continue
            model = str(event.get("model") or "")
            step_idx = event.get("step_index")
            if step_idx is not None:
                step_key = f"step:{step_idx}"
            else:
                seq += 1
                step_key = f"seq:{seq}:{stamp}"
            event_key = f"antigravity:{cid}:{step_key}"
            by_step[step_key] = [
                stamp, "antigravity", cid, cwd or "", model,
                in_tok, out_tok, cache_read, cache_write, event_key,
            ]
    return list(by_step.values())


def scan_local_logs(imported, warnings, roots_cfg, data_dir=DATA):
    cache = Path(data_dir) / "transcripts-v2.json"
    old = load(cache, {})
    sizes = {Path(name).name.lower(): value for name, value in imported.get("sizes", {}).items()}
    updated = {}
    wsl_seen = False
    file_errors = 0

    def is_wsl_path(p):
        s = str(p)
        return s.startswith("\\\\wsl") or s.startswith("//wsl")

    def cached_or_parse(path, parser):
        nonlocal file_errors
        key = str(path)
        try:
            stat = path.stat()
            stamp = [stat.st_size, stat.st_mtime_ns]
            cached = old.get(key)
            if cached and cached.get("stamp") == stamp:
                updated[key] = cached
                return cached["rows"]
            rows = parser(path)
            end = path.stat()
            if [end.st_size, end.st_mtime_ns] == stamp:
                updated[key] = {"stamp": stamp, "rows": rows}
            else:
                updated[key] = {"stamp": None, "rows": rows}
            return rows
        except OSError:
            file_errors += 1
            if key in old:
                updated[key] = old[key]
                return old[key].get("rows", [])
            return []

    collected = []

    # 1. Codex rollouts
    for home in roots_cfg["codex"]:
        try:
            if not (home / "sessions").is_dir() and not (home / "archived_sessions").is_dir():
                continue
        except OSError:
            continue
        if is_wsl_path(home):
            wsl_seen = True
        for sub in ("sessions", "archived_sessions"):
            root_dir = home / sub
            try:
                if not root_dir.is_dir():
                    continue
                files = list(root_dir.rglob("rollout-*.jsonl"))
            except OSError:
                file_errors += 1
                continue
            for path in files:
                match = SESSION_END_RE.search(path.stem)
                if not match:
                    continue
                try:
                    if sizes.get(path.name.lower()) == path.stat().st_size:
                        continue
                except OSError:
                    file_errors += 1
                    continue
                sid = match.group(1).lower()
                collected.extend(cached_or_parse(path, lambda p, s=sid: parse_rollout(p, s)))

    # 2. Claude Code transcripts
    for home in roots_cfg["claude"]:
        proj_root = home / "projects"
        try:
            if not proj_root.is_dir():
                continue
            if is_wsl_path(home):
                wsl_seen = True
            files = list(proj_root.rglob("*.jsonl"))
        except OSError:
            file_errors += 1
            continue
        for path in files:
            sid_match = UUID_RE.search(path.stem)
            fallback_sid = sid_match.group(0).lower() if sid_match else path.stem.lower()
            collected.extend(cached_or_parse(path, lambda p, s=fallback_sid: parse_claude_transcript(p, s)))

    # 3. Antigravity 1.5.18 plaintext metadata transcripts (skipping legacy encrypted .pb)
    for home in roots_cfg["antigravity"]:
        brain_root = home / "brain"
        try:
            if not brain_root.is_dir():
                continue
            if is_wsl_path(home):
                wsl_seen = True
            conv_dirs = [d for d in brain_root.iterdir() if d.is_dir()]
        except OSError:
            file_errors += 1
            continue
        agy_meta, _ = load_agy_summaries_meta(home)
        for conv_dir in conv_dirs:
            cid = conv_dir.name.strip().lower()
            if not UUID_RE.fullmatch(cid):
                continue
            transcript = conv_dir / ".system_generated" / "logs" / "transcript.jsonl"
            try:
                if not transcript.is_file():
                    continue
            except OSError:
                file_errors += 1
                continue
            verified_cwd = (agy_meta.get(cid) or {}).get("cwd", "")
            rows = cached_or_parse(transcript, lambda p, c=cid: parse_agy_transcript(p, c, ""))
            for row in rows:
                if verified_cwd and not row[3]:
                    collected.append([row[0], row[1], row[2], verified_cwd, *row[4:]])
                else:
                    collected.append(row)

    # Preserve previously cached WSL entries if WSL is temporarily unreachable on Windows.
    if roots_cfg.get("wsl_expected") and not wsl_seen:
        for key, entry in old.items():
            if key not in updated and (key.startswith("\\\\wsl") or key.startswith("//wsl")):
                updated[key] = entry
                collected.extend(entry.get("rows", []))
        warnings.append("WSL 日志目录暂不可达，已保留上次缓存的 WSL 记录")

    if file_errors:
        warnings.append(f"{file_errors} 个会话日志文件暂不可读")

    if updated != old:
        try:
            save(cache, updated)
        except OSError:
            warnings.append("本地增量用量缓存未能保存")

    return collected


def combine(base, new):
    cutoff = {}
    seen_keys = set()
    base_sigs = set()
    combined = []
    for row in base:
        stamp, source, session, proj, model, in_t, out_t, cr_t, cw_t, key = row
        nsrc = norm_source(source)
        normalized = [stamp, nsrc, session or "", proj or "", model or "", in_t, out_t, cr_t, cw_t, key or ""]
        combined.append(normalized)
        if session:
            sid = (nsrc, session.lower())
            cutoff[sid] = max(stamp, cutoff.get(sid, 0))
        if key:
            seen_keys.add(key)
        base_sigs.add((nsrc, (session or "").lower(), stamp, in_t or 0, out_t or 0))

    for row in new:
        stamp, source, session, proj, model, in_t, out_t, cr_t, cw_t, key = row
        nsrc = norm_source(source)
        sid = (nsrc, (session or "").lower())
        sig = (nsrc, (session or "").lower(), stamp, in_t or 0, out_t or 0)
        if session and stamp <= cutoff.get(sid, 0):
            continue
        if (key and key in seen_keys) or sig in base_sigs:
            continue
        if key:
            seen_keys.add(key)
        combined.append([stamp, nsrc, session or "", proj or "", model or "", in_t, out_t, cr_t, cw_t, key or ""])
    return combined


def lookup_price(prices, model):
    if not prices or not model:
        return None
    low = model.strip().lower()
    if low in prices:
        return prices[low]
    base = low.split("(")[0].strip()
    if base and base in prices:
        return prices[base]
    return None


def summaries(rows, prices, periods=(7, 30, 90, 0), today_override=None):
    today = today_override or date.today()
    dated = [(datetime.fromtimestamp(max(86400_000, int(row[0])) / 1000).date(), row) for row in rows]
    earliest = min((day for day, _ in dated), default=today)
    result = {}
    for days in periods:
        start = today - timedelta(days=days - 1) if days else earliest
        span_days = max(0, (today - start).days)
        buckets = max(1, (span_days + 18) // 18)
        trend = Counter()
        by_model = Counter()
        by_project = Counter()
        sessions = set()
        breakdown = [0, 0, 0, 0]
        known = [0, 0, 0, 0]
        requests = priced = 0
        cost = 0.0
        for day, row in dated:
            if not start <= day <= today:
                continue
            _, source, session, project, model, *usage, _ = row
            clean_vals = []
            for idx, val in enumerate(usage[:4]):
                if val is not None:
                    iv = max(0, int(val))
                    known[idx] += 1
                    breakdown[idx] += iv
                    clean_vals.append(iv)
                else:
                    clean_vals.append(0)
            total = sum(clean_vals)
            requests += 1
            if session:
                sessions.add((norm_source(source), session.lower()))
            trend[(day - start).days // buckets] += total
            by_model[model or "未知模型"] += total
            by_project[project or "未归属项目"] += total
            rates = lookup_price(prices, model)
            if rates is not None:
                priced += 1
                cost += sum(n * (rate or 0.0) for n, rate in zip(clean_vals, rates)) / 1_000_000
        result[str(days)] = {
            "total": sum(breakdown),
            "requests": requests,
            "sessions": len(sessions),
            "breakdown": breakdown,
            "known": known,
            "priced": priced,
            "cost": cost,
            "models": by_model.most_common(9),
            "projects": by_project.most_common(9),
            "trend": [
                [
                    (start + timedelta(days=i)).isoformat(),
                    min(today, start + timedelta(days=i + buckets - 1)).isoformat(),
                    trend[i // buckets],
                ]
                for i in range(0, span_days + 1, buckets)
            ],
        }
    return result


# ---------------------------------------------------------------------------
# Live Session Identity Resolution (Fail-Closed, Zero Guessing)
# ---------------------------------------------------------------------------

def proc_details(pid, descriptors=Path("/proc")):
    """Read /proc/<pid> exe, cmdline, environ PATH, and direct children when /proc exists."""
    info = {"exe": "", "cmdline": [], "path_env": None, "children": []}
    proc_dir = Path(descriptors) / str(pid)
    if not proc_dir.is_dir():
        return info
    try:
        info["exe"] = str((proc_dir / "exe").resolve())
    except OSError:
        pass
    try:
        raw_cmd = (proc_dir / "cmdline").read_bytes()
        info["cmdline"] = [part.decode("utf-8", errors="ignore") for part in raw_cmd.split(b"\0") if part]
    except OSError:
        pass
    try:
        raw_env = (proc_dir / "environ").read_bytes()
        for entry in raw_env.split(b"\0"):
            if entry.startswith(b"PATH="):
                info["path_env"] = entry[5:].decode("utf-8", errors="ignore")
                break
    except OSError:
        pass
    try:
        for entry in Path(descriptors).iterdir():
            if not entry.name.isdigit() or entry.name == str(pid):
                continue
            try:
                stat_txt = (entry / "stat").read_text(encoding="utf-8", errors="ignore")
                rparen = stat_txt.rfind(")")
                if rparen > 0:
                    fields = stat_txt[rparen + 2:].split()
                    if len(fields) >= 2 and int(fields[1]) == int(pid):
                        info["children"].append(int(entry.name))
            except (OSError, ValueError):
                continue
    except OSError:
        pass
    return info


def detect_live_provider(pid, process_name="", process_exe="", provider_hint="", descriptors=Path("/proc")):
    pinfo = proc_details(pid, descriptors) if pid else {"exe": "", "cmdline": [], "children": []}
    for token in (process_name, process_exe, pinfo["exe"], *pinfo["cmdline"]):
        matched = match_provider_token(token)
        if matched:
            return matched, pinfo
    base_proc = re.split(r"[\\/]", (process_name or "").strip())[-1].lower()
    base_proc = re.sub(r"\.exe$", "", base_proc)
    if base_proc in PLAIN_SHELLS and not pinfo["children"]:
        return "shell", pinfo
    # Check single child if shell wrapper launched an agent directly
    for child_pid in pinfo["children"]:
        cinfo = proc_details(child_pid, descriptors)
        for token in (cinfo["exe"], *cinfo["cmdline"]):
            matched = match_provider_token(token)
            if matched:
                return matched, pinfo
    hinted = match_provider_token(provider_hint)
    if hinted and base_proc not in PLAIN_SHELLS:
        return hinted, pinfo
    if base_proc in PLAIN_SHELLS:
        return "shell", pinfo
    return None, pinfo


def session_rollout(pid, descriptors=Path("/proc")):
    """Verify unique top-level Codex CLI rollout-*.jsonl open file descriptor."""
    candidates = set()
    proc_root = Path(descriptors)
    pids = [pid]
    pinfo = proc_details(pid, proc_root)
    if len(pinfo["children"]) == 1:
        pids.append(pinfo["children"][0])
    for target_pid in pids:
        fd_dir = proc_root / str(target_pid) / "fd"
        if not fd_dir.is_dir():
            continue
        for descriptor in fd_dir.glob("*"):
            try:
                path = descriptor.resolve(strict=True)
                if not path.name.startswith("rollout-") or path.suffix != ".jsonl":
                    continue
                name = SESSION_END_RE.search(path.stem)
                if not name or path in candidates:
                    continue
                with path.open("rb") as stream:
                    event = json.loads(stream.readline())
                payload = event.get("payload") or {}
                if (
                    event.get("type") == "session_meta"
                    and str(payload.get("id", "")).lower() == name.group(1).lower()
                    and payload.get("source") == "cli"
                ):
                    candidates.add(path)
            except (OSError, ValueError, RuntimeError):
                continue
        if candidates:
            break
    return next(iter(candidates)) if len(candidates) == 1 else None


def find_claude_command(pid, process_exe="", pinfo=None, config=None):
    if config and config.get("claude_bin"):
        return [str(config["claude_bin"])]
    pinfo = pinfo or {"exe": "", "cmdline": [], "path_env": None}
    # 1. Foreground executable or script from Core / /proc/<pid>
    for candidate in (process_exe, pinfo.get("exe", "")):
        if candidate and match_provider_token(candidate) == "claude" and Path(candidate).is_file():
            return [candidate]
    cmdline = pinfo.get("cmdline") or []
    if len(cmdline) >= 2 and match_provider_token(cmdline[1]) == "claude" and Path(cmdline[0]).is_file() and Path(cmdline[1]).is_file():
        return [cmdline[0], cmdline[1]]
    if len(cmdline) >= 1 and match_provider_token(cmdline[0]) == "claude" and Path(cmdline[0]).is_file():
        return [cmdline[0]]
    # 2. PATH from the foreground process's own environment, then current PATH
    for search_path in (pinfo.get("path_env"), os.environ.get("PATH")):
        if not search_path:
            continue
        found = shutil.which("claude", path=search_path)
        if found:
            return [found]
    # 3. Common user-local installation locations (WSL/Linux & Windows)
    fallbacks = [
        HOME / ".local" / "bin" / ("claude.exe" if os.name == "nt" else "claude"),
        HOME / ".npm-global" / "bin" / "claude",
    ]
    if os.name == "nt":
        appdata = os.environ.get("APPDATA")
        if appdata:
            fallbacks.append(Path(appdata) / "npm" / "claude.cmd")
    for fb in fallbacks:
        if fb.is_file():
            return [str(fb)]
    return None


def find_claude_session_file(session_id, claude_homes, cwd=""):
    """Locate exact <session_id>.jsonl under Claude projects without guessing."""
    sid = session_id.strip().lower()
    if not sid:
        return None, False
    matches = []
    for home in claude_homes:
        proj_root = Path(home) / "projects"
        if not proj_root.is_dir():
            continue
        if cwd:
            encoded = re.sub(r"[^A-Za-z0-9-]", "-", cwd)
            direct = proj_root / encoded / f"{sid}.jsonl"
            if direct.is_file():
                return direct, False
        try:
            for candidate in proj_root.rglob(f"{sid}.jsonl"):
                if "subagents" not in candidate.parts and candidate.is_file():
                    matches.append(candidate)
        except OSError:
            continue
    unique = list({str(p.resolve()): p for p in matches}.values())
    if len(unique) == 1:
        return unique[0], False
    if len(unique) > 1:
        return None, True
    return None, False


def resolve_claude_live(pid, process_exe, pinfo, claude_homes, config=None, runner=None):
    """Query `claude agents --json` with short timeout and match exact interactive PID."""
    cmd = find_claude_command(pid, process_exe=process_exe, pinfo=pinfo, config=config)
    if not cmd:
        return {"state": "unlinked", "provider": "claude", "reason": "未找到可执行的 claude 命令以核验当前终端 PID 对应的会话。"}
    exec_cmd = ["cmd.exe", "/d", "/s", "/c", *cmd, "agents", "--json"] if cmd[0].lower().endswith((".cmd", ".bat")) else [*cmd, "agents", "--json"]
    try:
        if runner is not None:
            raw_out, returncode = runner(exec_cmd, CLAUDE_AGENTS_TIMEOUT_SEC)
        else:
            completed = subprocess.run(
                exec_cmd,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=CLAUDE_AGENTS_TIMEOUT_SEC,
            )
            raw_out, returncode = completed.stdout, completed.returncode
    except (OSError, subprocess.SubprocessError):
        return {"state": "unlinked", "provider": "claude", "reason": "调用 claude agents --json 超时或失败，已放弃猜测会话。"}

    if returncode != 0 or not raw_out.strip():
        return {"state": "unlinked", "provider": "claude", "reason": "当前 Claude Code 版本未能返回活动代理列表（claude agents --json），无法安全绑定。"}

    try:
        parsed = json.loads(raw_out)
    except ValueError:
        return {"state": "unlinked", "provider": "claude", "reason": "claude agents --json 返回格式无效，已中止绑定。"}

    entries = parsed if isinstance(parsed, list) else parsed.get("agents") if isinstance(parsed, dict) else None
    if not isinstance(entries, list):
        return {"state": "unlinked", "provider": "claude"}

    target_pids = {int(pid)}
    for cpid in pinfo.get("children") or []:
        target_pids.add(int(cpid))

    matched = []
    for item in entries:
        if not isinstance(item, dict):
            continue
        try:
            item_pid = int(item.get("pid"))
        except (TypeError, ValueError):
            continue
        if item_pid not in target_pids:
            continue
        kind = str(item.get("kind") or "interactive").strip().lower()
        if kind not in ("interactive", "cli", "foreground", ""):
            continue
        sid = str(item.get("sessionId") or item.get("session_id") or "").strip()
        if sid:
            matched.append({"sessionId": sid.lower(), "cwd": str(item.get("cwd") or "")})

    unique_sids = {m["sessionId"]: m for m in matched}
    if len(unique_sids) == 0:
        return {"state": "unlinked", "provider": "claude", "reason": "在 claude agents --json 中未匹配到当前终端 PID 的交互式会话。"}
    if len(unique_sids) > 1:
        return {"state": "ambiguous-session", "provider": "claude"}

    chosen = next(iter(unique_sids.values()))
    tpath, ambiguous = find_claude_session_file(chosen["sessionId"], claude_homes, chosen["cwd"])
    if ambiguous:
        return {"state": "ambiguous-session", "provider": "claude"}
    return {
        "state": "ready",
        "provider": "claude",
        "sessionId": chosen["sessionId"],
        "transcriptPath": str(tpath) if tpath else None,
        "cwd": chosen["cwd"],
    }


def find_agy_home_for_log(log_path, agy_homes):
    resolved = Path(log_path).resolve()
    for parent in resolved.parents:
        if (parent / "brain").is_dir():
            return parent
    for home in agy_homes:
        if (Path(home) / "brain").is_dir():
            return Path(home)
    return None


def resolve_agy_live(pid, pinfo, agy_homes, descriptors=Path("/proc")):
    """Bounded adapter for Antigravity 1.5.18:
    1. Locate the process-owned unique cli-*.log file descriptor in /proc/<pid>/fd.
    2. Extract only strict `Starting conversation update stream for <UUID>` markers.
    3. Verify UUID exists under its brain root and exclude subagents via conversation_summaries.db.
    4. Fail closed if >1 distinct streams exist without verified top-level hierarchy metadata.
    """
    proc_root = Path(descriptors)
    if not proc_root.is_dir():
        return {
            "state": "unlinked",
            "provider": "antigravity",
            "reason": "当前主机不支持读取进程专有日志句柄，已拒绝猜测 Antigravity 会话（历史汇总仍可用）。",
        }

    candidate_pids = [pid]
    if len(pinfo.get("children") or []) == 1:
        candidate_pids.append(pinfo["children"][0])

    cli_logs = set()
    for target_pid in candidate_pids:
        fd_dir = proc_root / str(target_pid) / "fd"
        if not fd_dir.is_dir():
            continue
        for descriptor in fd_dir.glob("*"):
            try:
                resolved = descriptor.resolve(strict=True)
                if resolved.is_file() and resolved.name.startswith("cli-") and resolved.suffix == ".log":
                    cli_logs.add(resolved)
            except (OSError, RuntimeError):
                continue
        if cli_logs:
            break

    if len(cli_logs) == 0:
        return {
            "state": "unlinked",
            "provider": "antigravity",
            "reason": "未在此 Antigravity 进程中检测到已打开的 cli-*.log 会话流句柄。",
        }
    if len(cli_logs) > 1:
        return {
            "state": "ambiguous-session",
            "provider": "antigravity",
            "reason": "进程持有多个 cli-*.log 句柄，无法唯一确认所属实例，已安全中止绑定。",
        }

    cli_log = next(iter(cli_logs))
    agy_home = find_agy_home_for_log(cli_log, agy_homes)
    if not agy_home:
        return {"state": "unlinked", "provider": "antigravity"}

    stream_ids = []
    try:
        with cli_log.open("rb") as stream:
            for raw_line in stream:
                if b"Starting conversation update stream for " not in raw_line:
                    continue
                text = raw_line.decode("utf-8", errors="ignore")
                match = AGY_STREAM_RE.match(text)
                if match:
                    cid = match.group(1).lower()
                    if not stream_ids or stream_ids[-1] != cid:
                        stream_ids.append(cid)
    except OSError:
        return {"state": "unlinked", "provider": "antigravity"}

    if not stream_ids:
        return {
            "state": "unlinked",
            "provider": "antigravity",
            "reason": "当前 Antigravity 进程尚未建立活跃对话流（新启动但尚未进入对话，或为不支持的旧会话格式）。",
        }

    meta, db_loaded = load_agy_summaries_meta(agy_home)
    distinct_ids = list(dict.fromkeys(stream_ids))

    valid_roots = []
    for cid in stream_ids:
        conv_dir = agy_home / "brain" / cid
        if not conv_dir.is_dir():
            continue
        entry_meta = meta.get(cid)
        if entry_meta and entry_meta.get("is_subagent"):
            continue
        # If multiple distinct conversations streamed in one process, require positive root verification
        # from conversation_summaries.db so a subagent stream can never be mistaken for the root session.
        if len(distinct_ids) > 1:
            if not db_loaded or not entry_meta or not entry_meta.get("verified_root"):
                return {
                    "state": "ambiguous-session",
                    "provider": "antigravity",
                    "reason": "进程日志包含多个会话流且缺少顶层会话库校验记录，已拒绝猜测。",
                }
        valid_roots.append(cid)

    if not valid_roots:
        return {
            "state": "unlinked",
            "provider": "antigravity",
            "reason": "未能在此 Antigravity 数据目录中确认唯一的顶层对话记录。",
        }

    chosen_id = valid_roots[-1]
    transcript = agy_home / "brain" / chosen_id / ".system_generated" / "logs" / "transcript.jsonl"
    verified_cwd = (meta.get(chosen_id) or {}).get("cwd", "")
    return {
        "state": "ready",
        "provider": "antigravity",
        "sessionId": chosen_id,
        "transcriptPath": str(transcript) if transcript.is_file() else None,
        "cwd": verified_cwd,
    }


def compute_single_session_stats(provider, session_id, transcript_path, roots_cfg, prices, cwd=""):
    rows = []
    tpath = Path(transcript_path) if transcript_path else None
    if tpath and not tpath.is_file():
        tpath = None

    if tpath is None and session_id:
        sid = session_id.strip().lower()
        if provider == "claude":
            found, ambiguous = find_claude_session_file(sid, roots_cfg["claude"], cwd)
            if not ambiguous and found:
                tpath = found
        elif provider == "antigravity":
            for home in roots_cfg["antigravity"]:
                cand = Path(home) / "brain" / sid / ".system_generated" / "logs" / "transcript.jsonl"
                if cand.is_file():
                    tpath = cand
                    if not cwd:
                        agy_meta, _ = load_agy_summaries_meta(home)
                        cwd = (agy_meta.get(sid) or {}).get("cwd", "")
                    break
        elif provider == "codex":
            for home in roots_cfg["codex"]:
                for sub in ("sessions", "archived_sessions"):
                    rdir = Path(home) / sub
                    if not rdir.is_dir():
                        continue
                    matches = list(rdir.rglob(f"rollout-*{sid}.jsonl"))
                    if len(matches) == 1:
                        tpath = matches[0]
                        break

    sid_exact = session_id.strip().lower() if session_id else None
    if tpath and tpath.is_file():
        if provider == "codex":
            rows = parse_rollout(tpath, session_id)
        elif provider == "claude":
            rows = parse_claude_transcript(tpath, fallback_session="", only_session_id=sid_exact)
        elif provider == "antigravity":
            rows = parse_agy_transcript(tpath, session_id, cwd)
        if sid_exact:
            rows = [row for row in rows if (row[2] or "").strip().lower() == sid_exact]
        if not cwd and rows and rows[-1][3]:
            cwd = rows[-1][3]

    summary = summaries(rows, prices, (0,))["0"]
    summary.pop("projects", None)
    summary.pop("trend", None)
    return summary, (str(tpath) if tpath else None), cwd


def resolve_live_target(query, roots_cfg, descriptors=Path("/proc"), config=None, claude_runner=None):
    pid = query.get("pid")
    machine = str(query.get("machine") or "")
    process_name = str(query.get("processName") or "")
    process_exe = str(query.get("processExe") or "")
    provider_hint = str(query.get("providerHint") or "")

    if not pid:
        return {"state": "no-agent"}

    provider, pinfo = detect_live_provider(
        pid,
        process_name=process_name,
        process_exe=process_exe,
        provider_hint=provider_hint,
        descriptors=descriptors,
    )
    if provider == "shell":
        return {"state": "no-agent"}
    if not provider:
        return {"state": "unsupported-agent"}

    if provider == "codex":
        if not Path(descriptors).is_dir() or (os.name == "nt" and machine != "wsl"):
            return {"state": "unsupported-host-codex", "provider": "codex"}
        rollout = session_rollout(int(pid), descriptors=descriptors)
        if not rollout:
            return {
                "state": "unlinked",
                "provider": "codex",
                "reason": "暂未在此终端进程句柄中定位到唯一的顶层 Codex 会话日志。",
            }
        sid = SESSION_END_RE.search(rollout.stem).group(1).lower()
        return {
            "state": "ready",
            "provider": "codex",
            "sessionId": sid,
            "transcriptPath": str(rollout),
            "cwd": str(query.get("cwd") or ""),
        }

    if provider == "claude":
        return resolve_claude_live(
            int(pid),
            process_exe=process_exe,
            pinfo=pinfo,
            claude_homes=roots_cfg["claude"],
            config=config,
            runner=claude_runner,
        )

    if provider == "antigravity":
        return resolve_agy_live(
            int(pid),
            pinfo=pinfo,
            agy_homes=roots_cfg["antigravity"],
            descriptors=descriptors,
        )

    return {"state": "unsupported-agent"}


def handle_session_query(query, config=None, descriptors=Path("/proc"), claude_runner=None):
    if not isinstance(query, dict) or not query.get("terminal"):
        return {"state": "missing-terminal"}

    data_dir = Path(config["data_dir"]) if config and "data_dir" in config else DATA
    roots_cfg = default_roots(config)
    prices = (config.get("prices") if config and "prices" in config else None)
    if prices is None:
        prices = load(data_dir / "imported.json", {}).get("prices", {})

    pinned = query.get("pinned")
    live = resolve_live_target(
        query,
        roots_cfg=roots_cfg,
        descriptors=descriptors,
        config=config,
        claude_runner=claude_runner,
    )

    if isinstance(pinned, dict) and pinned.get("sessionId") and pinned.get("provider"):
        p_provider = norm_source(pinned["provider"])
        p_sid = str(pinned["sessionId"]).strip().lower()
        p_path = pinned.get("transcriptPath")
        stats, resolved_path, resolved_cwd = compute_single_session_stats(
            p_provider, p_sid, p_path, roots_cfg, prices, str(query.get("cwd") or "")
        )
        session_changed = False
        live_state = "matched"
        live_sid = p_sid
        if live.get("state") == "ready":
            live_sid = str(live.get("sessionId") or "").lower()
            if norm_source(live.get("provider")) != p_provider or live_sid != p_sid:
                session_changed = True
                live_state = "switched"
        else:
            session_changed = True
            live_state = "exited"
            live_sid = None

        return {
            "state": "ready",
            "provider": p_provider,
            "providerLabel": PROVIDER_LABELS.get(p_provider, p_provider),
            "sessionId": p_sid,
            "transcriptPath": resolved_path,
            "cwd": resolved_cwd or str(query.get("cwd") or ""),
            "sessionChanged": session_changed,
            "liveState": live_state,
            "liveSessionId": live_sid,
            "stats": stats,
        }

    if live.get("state") != "ready":
        prov = live.get("provider")
        return {
            **live,
            **({"providerLabel": PROVIDER_LABELS.get(prov, prov)} if prov else {}),
        }

    provider = norm_source(live["provider"])
    sid = str(live["sessionId"]).strip().lower()
    stats, resolved_path, resolved_cwd = compute_single_session_stats(
        provider, sid, live.get("transcriptPath"), roots_cfg, prices, live.get("cwd") or str(query.get("cwd") or "")
    )
    return {
        "state": "ready",
        "provider": provider,
        "providerLabel": PROVIDER_LABELS.get(provider, provider),
        "sessionId": sid,
        "transcriptPath": resolved_path,
        "cwd": resolved_cwd or live.get("cwd") or str(query.get("cwd") or ""),
        "sessionChanged": False,
        "liveState": "matched",
        "liveSessionId": sid,
        "stats": stats,
    }


def session_summary(pid, descriptors=Path("/proc")):
    """Legacy --session <pid> entrypoint retained for compatibility."""
    return handle_session_query(
        {"terminal": f"pid:{pid}", "machine": "wsl", "pid": int(pid), "processName": "codex"},
        descriptors=descriptors,
    )


def collect_history(config=None):
    data_dir = Path(config["data_dir"]) if config and "data_dir" in config else DATA
    db_path = Path(config["db_path"]) if config and "db_path" in config else DATABASE
    roots_cfg = default_roots(config)
    today_override = date.fromisoformat(config["today"]) if config and "today" in config else None

    warnings = []
    imported = history(warnings, data_dir=data_dir, db_path=db_path)
    base = imported.get("rows", [])
    local_rows = scan_local_logs(imported, warnings, roots_cfg, data_dir=data_dir)
    rows = combine(base, local_rows)
    by_source = Counter(norm_source(row[1]) for row in rows)
    prices = config["prices"] if config and "prices" in config else imported.get("prices", {})
    return {
        "imported": len(base),
        "added": len(rows) - len(base),
        "sources": {
            "codex": by_source.get("codex", 0),
            "claude": by_source.get("claude", 0),
            "antigravity": by_source.get("antigravity", 0),
        },
        "warnings": warnings,
        "ranges": summaries(rows, prices, today_override=today_override),
    }


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    config = None
    if "--config-json" in args:
        idx = args.index("--config-json")
        config = load(args[idx + 1], {})
        del args[idx:idx + 2]

    if len(args) == 2 and args[0] == "--session-query":
        try:
            query = json.loads(args[1])
        except ValueError:
            query = {}
        print(json.dumps(handle_session_query(query, config=config), ensure_ascii=False, separators=(",", ":")))
    elif len(args) == 2 and args[0] == "--session":
        print(json.dumps(session_summary(int(args[1])), ensure_ascii=False, separators=(",", ":")))
    else:
        print(json.dumps(collect_history(config=config), ensure_ascii=False, separators=(",", ":")))


if __name__ == "__main__":
    main()
