"""JSON-RPC client for Herdr Core (`hc connect`)."""

from __future__ import annotations

import json
import os
import re
import select
import shutil
import socket
import subprocess
import threading
import time
from typing import Any


_MACHINE_PREFIX_RE = re.compile(r"^[^/]+/((?:sp|tb)[0-9a-zA-Z_-]+)$")


def default_herdr_core_socket_path() -> str:
    runtime_dir = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    return os.path.join(runtime_dir, "herdr-core", "default.sock")


def is_herdr_core_running(socket_path: str | None = None) -> bool:
    """Return True iff an existing `herdr-core serve` is listening on its Unix socket.

    Never invokes `hc` and never auto-spawns `herdr-core`, preventing systemd services
    (which lack Windows/WSL proxy env vars) from starting a proxy-less `herdr-core`.
    """
    sock_path = socket_path or default_herdr_core_socket_path()
    if not os.path.exists(sock_path):
        return False
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        s.settimeout(0.2)
        s.connect(sock_path)
        return True
    except OSError:
        return False
    finally:
        try:
            s.close()
        except OSError:
            pass


def strip_machine_prefix(raw_id: str | None, machine: str = "wsl") -> str:
    if not raw_id:
        return ""
    if machine and raw_id.startswith(f"{machine}/"):
        return raw_id[len(machine) + 1 :]
    m = _MACHINE_PREFIX_RE.match(raw_id)
    return m.group(1) if m else raw_id


def strip_terminal_machine_prefix(address: str | None, machine: str = "wsl") -> str:
    if not address:
        return ""
    if machine and address.startswith(f"{machine}/"):
        return address[len(machine) + 1 :]
    if "/" in address:
        return address.split("/", 1)[1]
    return address


def extract_tab_terminals(root: Any) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()

    def walk(node: Any) -> None:
        if not isinstance(node, dict):
            return
        content = node.get("content")
        if isinstance(content, dict):
            addr = content.get("terminal")
            if isinstance(addr, str) and addr and addr not in seen:
                seen.add(addr)
                found.append(addr)
        for child in node.get("children") or []:
            walk(child)

    walk(root)
    return found


class CoreError(Exception):
    pass


class CoreUnavailableError(CoreError):
    pass


class CoreTimeoutError(CoreError):
    pass


class CoreRpcError(CoreError):
    def __init__(self, code: int, message: str, kind: str | None = None, hint: str | None = None) -> None:
        self.code = code
        self.kind = kind
        self.hint = hint
        detail = f"{kind}: {message}" if kind and kind not in message else message
        if hint:
            detail = f"{detail} ({hint})"
        super().__init__(detail)


class CoreClient:
    """Thread-safe line-delimited JSON-RPC client over `hc connect`."""

    def __init__(
        self,
        hc_bin: str = "hc",
        timeout: float = 10.0,
        *,
        allow_autostart: bool = True,
        socket_path: str | None = None,
    ) -> None:
        self.hc_bin = hc_bin
        self.timeout = timeout
        self.allow_autostart = allow_autostart
        self.socket_path = socket_path
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._req_id = 0

    def close(self) -> None:
        with self._lock:
            self._close_locked()

    def _close_locked(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
        except OSError:
            pass
        try:
            proc.terminate()
            proc.wait(timeout=1.5)
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=0.5)
            except Exception:
                pass

    def _ensure_proc_locked(self) -> subprocess.Popen[str]:
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        self._close_locked()
        if not self.allow_autostart and not is_herdr_core_running(self.socket_path):
            raise CoreUnavailableError("电脑 Herdr 尚未启动，跳过连接以避免覆盖 WSL 代理环境")
        hc_path = shutil.which(self.hc_bin) or (
            os.path.expanduser("~/.local/bin/hc") if os.path.isfile(os.path.expanduser("~/.local/bin/hc")) else None
        )
        if not hc_path:
            raise CoreUnavailableError(f"未找到 Herdr Core CLI (`{self.hc_bin}`)")
        try:
            proc = subprocess.Popen(
                [hc_path, "connect"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
            )
        except OSError as exc:
            raise CoreUnavailableError(f"无法启动 hc connect: {exc}") from exc
        self._proc = proc
        return proc

    def _readline_exact(self, proc: subprocess.Popen[str], timeout: float) -> str:
        assert proc.stdout is not None
        fd = proc.stdout.fileno()
        deadline = time.monotonic() + timeout
        buf = bytearray()
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise CoreTimeoutError(f"Herdr Core 请求超时 ({timeout:.1f}s)")
            ready, _, _ = select.select([fd], [], [], min(remaining, 0.25))
            if not ready:
                if proc.poll() is not None:
                    break
                continue
            ch = os.read(fd, 1)
            if not ch:
                break
            if ch == b"\n":
                return buf.decode("utf-8", errors="replace")
            buf.extend(ch)
        if buf:
            return buf.decode("utf-8", errors="replace")
        raise CoreUnavailableError("无法连接到 Herdr Core（连接已断开）")

    def call(self, method: str, params: dict[str, Any] | None = None, timeout: float | None = None) -> Any:
        eff_timeout = self.timeout if timeout is None else timeout
        with self._lock:
            last_exc: Exception | None = None
            for attempt in range(2):
                proc = self._ensure_proc_locked()
                self._req_id += 1
                req_id = self._req_id
                payload = (
                    json.dumps(
                        {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}},
                        ensure_ascii=False,
                        separators=(",", ":"),
                    )
                    + "\n"
                )
                try:
                    assert proc.stdin is not None
                    proc.stdin.write(payload)
                    proc.stdin.flush()
                except OSError as exc:
                    self._close_locked()
                    last_exc = CoreUnavailableError(str(exc))
                    if attempt == 0 and method in ("hello", "doc.get", "terminal.list", "terminal.get", "terminal.read"):
                        continue
                    raise last_exc from exc
                try:
                    while True:
                        line = self._readline_exact(proc, eff_timeout)
                        if not line.strip():
                            continue
                        resp = json.loads(line)
                        if not isinstance(resp, dict) or resp.get("id") != req_id:
                            continue
                        if resp.get("error") is not None:
                            err = resp["error"]
                            data = err.get("data") if isinstance(err.get("data"), dict) else {}
                            raise CoreRpcError(
                                code=int(err.get("code", -32000)),
                                message=str(err.get("message", "Core RPC error")),
                                kind=data.get("kind"),
                                hint=data.get("hint"),
                            )
                        return resp.get("result")
                except (CoreTimeoutError, CoreRpcError):
                    if isinstance(last_exc, CoreTimeoutError):
                        self._close_locked()
                    raise
                except (CoreUnavailableError, json.JSONDecodeError, OSError) as exc:
                    self._close_locked()
                    last_exc = exc if isinstance(exc, CoreUnavailableError) else CoreUnavailableError(str(exc))
                    if attempt == 0 and method in ("hello", "doc.get", "terminal.list", "terminal.get", "terminal.read"):
                        continue
                    raise last_exc from exc
            assert last_exc is not None
            raise last_exc

    def hello(self) -> dict[str, Any]:
        res = self.call("hello", {})
        return res if isinstance(res, dict) else {}

    def doc_get(self, name: str = "herdr-app") -> tuple[Any, int]:
        res = self.call("doc.get", {"name": name})
        if not isinstance(res, dict):
            return None, 0
        return res.get("value"), int(res.get("version") or 0)

    def terminal_list(self, *, all_terminals: bool = False, labels: dict[str, str] | None = None) -> list[dict[str, Any]]:
        params: dict[str, Any] = {}
        if all_terminals:
            params["all"] = True
        if labels:
            params["labels"] = labels
        res = self.call("terminal.list", params)
        if not isinstance(res, dict):
            return []
        return [t for t in (res.get("terminals") or []) if isinstance(t, dict)]

    def terminal_get(self, address: str) -> dict[str, Any] | None:
        addr = strip_terminal_machine_prefix(address)
        try:
            res = self.call("terminal.get", {"terminal": addr})
            return res if isinstance(res, dict) else None
        except CoreRpcError as exc:
            if exc.kind == "not_found":
                return None
            raise

    def terminal_read(self, address: str, *, history: int = 0) -> str:
        addr = strip_terminal_machine_prefix(address)
        params: dict[str, Any] = {"terminal": addr}
        if history > 0:
            params["history"] = history
        res = self.call("terminal.read", params)
        if isinstance(res, dict):
            # Core returns `screen` or `text` or `output` depending on version
            for k in ("text", "screen", "output", "content"):
                if isinstance(res.get(k), str):
                    return res[k]
        return ""

    def terminal_send(self, address: str, text: str) -> Any:
        addr = strip_terminal_machine_prefix(address)
        return self.call("terminal.send", {"terminal": addr, "text": text})

    def terminal_keys(self, address: str, keys: list[str]) -> Any:
        addr = strip_terminal_machine_prefix(address)
        return self.call("terminal.keys", {"terminal": addr, "keys": keys})

    def terminal_interrupt(self, address: str) -> Any:
        addr = strip_terminal_machine_prefix(address)
        return self.call("terminal.interrupt", {"terminal": addr})

    def terminal_label(self, address: str, labels: dict[str, str]) -> Any:
        addr = strip_terminal_machine_prefix(address)
        return self.call("terminal.label", {"terminal": addr, "labels": labels})

    def terminal_run(
        self,
        *,
        cwd: str,
        argv: list[str],
        labels: dict[str, str],
        env: dict[str, str] | None = None,
        keep: bool = True,
        no_parent: bool = True,
        timeout: float = 15.0,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "cwd": cwd,
            "argv": argv,
            "labels": labels,
            "keep": keep,
            "no_parent": no_parent,
            "wait": False,
        }
        if env:
            params["env"] = env
        res = self.call("terminal.run", params, timeout=timeout)
        if not isinstance(res, dict):
            raise CoreError("terminal.run 返回异常")
        return res
