"""Configuration, agent CLI specs, PATH discovery, and resume command builders."""

from __future__ import annotations

import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path


DEFAULT_SHARED_JSON = os.path.expanduser("~/.config/herdr-app/shared.json")
DEFAULT_STATE_DIR = os.path.expanduser("~/.local/state/herdr-t3-bridge")
DEFAULT_BINDINGS_FILE = os.path.join(DEFAULT_STATE_DIR, "bindings.json")
DEFAULT_ACP_BIN = os.path.expanduser("~/.local/bin/herdr-acp")
DEFAULT_PROVIDER_INSTANCE_ID = "herdr"
DEFAULT_PROVIDER_DISPLAY_NAME = "Herdr"
DEFAULT_MACHINE = "wsl"

# Same interactive login shell wrapper used by Herdr App on WSL.
LOGIN_SHELL_WRAPPER = (
    'shell=${SHELL:-/bin/sh}\n'
    'case "${shell##*/}" in\n'
    '  fish) exec "$shell" -lic \'command $argv[2..]; exec $argv[1] -li\' "$shell" "$@" ;;\n'
    '  sh|bash|zsh|dash|ksh) exec "$shell" -lic \'"$@"; exec "$0" -li\' "$shell" "$@" ;;\n'
    '  *) exec sh -c \'"$@"; exec "${SHELL:-sh}" -i\' sh "$@" ;;\n'
    'esac'
)


@dataclass(frozen=True)
class AgentSpec:
    key: str
    name: str
    model_id: str
    binary: str
    start_argv: tuple[str, ...]


AGENTS: tuple[AgentSpec, ...] = (
    AgentSpec(
        key="codex",
        name="Codex",
        model_id="herdr-codex",
        binary="codex",
        start_argv=("codex", "--no-daemon", "--approve-for-me"),
    ),
    AgentSpec(
        key="claude",
        name="Claude Code",
        model_id="herdr-claude",
        binary="claude",
        start_argv=("claude", "--permission-mode", "auto"),
    ),
    AgentSpec(
        key="antigravity",
        name="Antigravity",
        model_id="herdr-antigravity",
        binary="agy",
        start_argv=("agy", "--mode", "auto"),
    ),
)

AGENTS_BY_KEY: dict[str, AgentSpec] = {a.key: a for a in AGENTS}
AGENTS_BY_MODEL: dict[str, AgentSpec] = {a.model_id: a for a in AGENTS}


def build_agent_start_argv(
    provider: str,
    native_session_id: str | None = None,
    *,
    use_login_shell_wrapper: bool = True,
) -> list[str]:
    """Build exact argv to start or resume a Codex / Claude Code / Antigravity session."""
    key = (provider or "codex").strip().lower()
    sid = (native_session_id or "").strip()

    if key == "codex":
        base = ["codex", "--no-daemon", "--approve-for-me"]
        cmd = [*base, "resume", sid] if sid else base
    elif key == "claude":
        base = ["claude", "--permission-mode", "auto"]
        cmd = [*base, "--resume", sid] if sid else base
    elif key == "antigravity":
        base = ["agy", "--mode", "auto"]
        cmd = [*base, "--conversation", sid] if sid else base
    else:
        cmd = [os.environ.get("SHELL") or "/bin/bash", "-li"]
        return cmd

    if use_login_shell_wrapper:
        return ["sh", "-c", LOGIN_SHELL_WRAPPER, "sh", *cmd]
    return cmd


def _semver_key(dirname: str) -> tuple[int, ...]:
    nums = [int(p) for p in re.findall(r"\d+", dirname)]
    return tuple(nums) if nums else (0,)


def discover_tool_path_dirs(extra_dirs: tuple[str, ...] = ()) -> list[str]:
    candidates: list[str] = [os.path.expanduser(d) for d in extra_dirs if d]
    local_bin = os.path.expanduser("~/.local/bin")
    candidates.append(local_bin)

    nvm_bin_env = os.environ.get("NVM_BIN")
    if nvm_bin_env:
        candidates.append(os.path.expanduser(nvm_bin_env))

    node_link = os.path.join(local_bin, "node")
    if os.path.exists(node_link):
        real_dir = os.path.dirname(os.path.realpath(node_link))
        if real_dir:
            candidates.append(real_dir)

    nvm_root = Path(os.path.expanduser("~/.nvm/versions/node"))
    if nvm_root.is_dir():
        try:
            vdirs = sorted((p for p in nvm_root.iterdir() if p.is_dir()), key=lambda p: _semver_key(p.name), reverse=True)
            for vd in vdirs:
                candidates.append(str(vd / "bin"))
        except OSError:
            pass

    seen: set[str] = set()
    out: list[str] = []
    for path in candidates:
        norm = os.path.normpath(path)
        if norm not in seen and os.path.isdir(norm):
            seen.add(norm)
            out.append(norm)
    return out


def build_merged_path(extra_dirs: tuple[str, ...] = ()) -> str:
    discovered = discover_tool_path_dirs(extra_dirs)
    existing = os.environ.get("PATH", "").split(os.pathsep)
    seen: set[str] = set()
    merged: list[str] = []
    for item in [*discovered, *existing]:
        if not item:
            continue
        norm = os.path.normpath(item)
        if norm not in seen:
            seen.add(norm)
            merged.append(item)
    return os.pathsep.join(merged)


def find_binary(name: str, extra_dirs: tuple[str, ...] = ()) -> str | None:
    return shutil.which(name, path=build_merged_path(extra_dirs))


def discover_shared_json_path() -> str:
    env_path = os.environ.get("HERDR_SHARED_JSON")
    if env_path:
        return os.path.expanduser(env_path)
    users_root = Path("/mnt/c/Users")
    if users_root.is_dir():
        try:
            for entry in sorted(users_root.iterdir()):
                if entry.name.lower() in ("public", "default", "default user", "all users"):
                    continue
                cand = entry / ".config" / "herdr-app" / "shared.json"
                if cand.is_file():
                    return str(cand)
        except OSError:
            pass
    if os.path.isfile(DEFAULT_SHARED_JSON):
        return DEFAULT_SHARED_JSON
    return DEFAULT_SHARED_JSON
