#!/usr/bin/python3
import base64
import json
import os
from pathlib import Path
import re
import secrets
import socket
import stat
import subprocess
import sys
import time

TIMEOUT = 25
POWERSHELL = "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
TOKEN = re.compile(r"[0-9a-f]{40}")
CHOICES = {b"allow", b"deny", b"review"}


def discover_toast_script():
    env_path = os.environ.get("HERDR_TOAST_SCRIPT", "").strip()
    if env_path:
        return env_path
    users_root = Path("/mnt/c/Users")
    if users_root.is_dir():
        for entry in sorted(users_root.iterdir()):
            if entry.name.lower() in ("public", "default", "default user", "all users"):
                continue
            cand = entry / ".config" / "herdr-app" / "mods" / "cli-tabs" / "windows-alert.ps1"
            if cand.is_file():
                return f"C:\\Users\\{entry.name}\\.config\\herdr-app\\mods\\cli-tabs\\windows-alert.ps1"
    return ""


def ticket_dir():
    directory = Path(f"/run/user/{os.getuid()}/herdr-win-approval")
    directory.mkdir(mode=0o700, exist_ok=True)
    mode = directory.lstat()
    if not stat.S_ISDIR(mode.st_mode) or mode.st_uid != os.getuid() or mode.st_mode & 0o077:
        raise OSError("Herdr approval socket directory is not private")
    return directory


def answer(token, choice):
    if not TOKEN.fullmatch(token) or choice.encode() not in CHOICES:
        return 2
    try:
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(2)
            client.connect(str(ticket_dir() / token))
            client.sendall(choice.encode())
            client.shutdown(socket.SHUT_WR)
            with client.makefile("rb") as reply:
                return 0 if reply.read(2) == b"OK" else 1
    except OSError:
        return 1


def notify(agent, terminal, token, command, cwd):
    toast_script = discover_toast_script()
    if not toast_script:
        raise FileNotFoundError("Herdr windows-alert.ps1 not found")
    details = base64.b64encode((command + "\n" + cwd).encode()).decode()
    subprocess.run([
        POWERSHELL, "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden",
        "-File", toast_script, "-Alert", "blocked", "-AgentLabel", f"{agent} · {terminal}",
        "-Terminal", terminal, "-ApprovalToken", token, "-ApprovalDetails", details,
    ], check=True, timeout=5, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def pending_requests():
    directory = ticket_dir()
    requests = []
    now = time.monotonic()
    for metadata in directory.glob("*.json"):
        token = metadata.stem
        if not TOKEN.fullmatch(token) or not (directory / token).is_socket():
            continue
        try:
            request = json.loads(metadata.read_text())
            if request["deadline"] > now:
                requests.append({
                    "token": token,
                    **{key: request[key] for key in ("agent", "terminal", "command", "cwd")},
                })
        except (OSError, ValueError, TypeError, KeyError):
            continue
    return sorted(requests, key=lambda request: request["token"])


def read_decision(agent, terminal, command, cwd):
    token = secrets.token_hex(20)
    path = ticket_dir() / token
    metadata = path.with_suffix(".json")
    temporary = path.with_suffix(".tmp")
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(str(path))
        try:
            server.listen(2)
            deadline = time.monotonic() + TIMEOUT
            temporary.write_text(json.dumps({
                "deadline": deadline, "agent": agent, "terminal": terminal, "command": command, "cwd": cwd,
            }))
            temporary.replace(metadata)
            notify(agent, terminal, token, command, cwd)
            while (remaining := deadline - time.monotonic()) > 0:
                server.settimeout(remaining)
                connection, _ = server.accept()
                with connection:
                    connection.settimeout(min(1, remaining))
                    try:
                        with connection.makefile("rb") as request:
                            decision = request.read(7)
                        if decision not in CHOICES or time.monotonic() >= deadline:
                            continue
                        connection.sendall(b"OK")
                        return decision.decode()
                    except OSError:
                        continue
        finally:
            path.unlink(missing_ok=True)
            metadata.unlink(missing_ok=True)
            temporary.unlink(missing_ok=True)
    return None


def hook(agent):
    terminal = os.environ.get("HC_TERMINAL_ID", "")
    if not os.environ.get("WSL_DISTRO_NAME") or not re.fullmatch(r"t[0-9a-z]{1,24}", terminal):
        return
    core_socket = os.environ.get("HC_TERMINAL_SOCKET", "")
    if not core_socket or not Path(core_socket).is_socket():
        return
    event = json.load(sys.stdin)
    if event.get("hook_event_name") != "PermissionRequest" or event.get("tool_name") != "Bash":
        return
    tool = event.get("tool_input") or {}
    reason = tool.get("description")
    if agent == "Codex" and isinstance(reason, str) and reason.startswith("network-access "):
        return
    if tool.get("dangerouslyDisableSandbox"):
        return
    command = tool.get("command")
    cwd = tool.get("workdir") or tool.get("cwd") or event.get("cwd")
    # shortcut: only short plain-text requests fit entirely in a Windows banner.
    if not isinstance(command, str) or not re.fullmatch(r"[ -~]{1,68}", command) or not command.strip():
        return
    if not isinstance(cwd, str) or not re.fullmatch(r"/[ -~]{0,53}", cwd):
        return
    choice = read_decision(agent, f"wsl/{terminal}", command, cwd)
    if choice not in ("allow", "deny"):
        return
    decision = {"behavior": choice}
    if choice == "deny":
        decision["message"] = "User denied this request in the Herdr Windows notification."
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": decision}}))


if __name__ == "__main__":
    args = sys.argv[1:]
    if args == ["pending"]:
        print(json.dumps(pending_requests()))
        sys.exit(0)
    if len(args) == 3 and args[0] == "respond":
        sys.exit(answer(*args[1:]))
    if len(args) == 1 and args[0] in ("Codex", "Claude Code"):
        try:
            hook(args[0])
        except (OSError, subprocess.SubprocessError, AttributeError, ValueError):
            pass  # Leave the permission decision with the agent's normal prompt.
