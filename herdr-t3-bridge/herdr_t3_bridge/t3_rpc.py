"""Pure-stdlib WebSocket Effect-RPC client for local T3 Code server."""

from __future__ import annotations

import base64
import json
import os
import shutil
import socket
import sqlite3
import struct
import subprocess
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from .config import (
    DEFAULT_ACP_BIN,
    DEFAULT_PROVIDER_DISPLAY_NAME,
    DEFAULT_PROVIDER_INSTANCE_ID,
)

DEFAULT_AGY_QUOTA_SOURCE_ID = "antigravity-local"
DEFAULT_AGY_QUOTA_URL = "http://127.0.0.1:3774/quota"


class T3RpcError(Exception):
    pass


def read_t3_origin() -> str:
    runtime_file = Path(os.path.expanduser("~/.t3/userdata/server-runtime.json"))
    if not runtime_file.is_file():
        raise T3RpcError("未找到 T3 运行状态文件 (~/.t3/userdata/server-runtime.json)，请确认 t3code.service 正在运行。")
    data = json.loads(runtime_file.read_text(encoding="utf-8"))
    origin = str(data.get("origin") or "").rstrip("/")
    if not origin:
        raise T3RpcError("T3 server-runtime.json 缺少 origin 字段。")
    return origin


def _t3_bin() -> str:
    found = shutil.which("t3")
    if found:
        return found
    local = os.path.expanduser("~/.local/bin/t3")
    if os.path.isfile(local):
        return local
    raise T3RpcError("未找到 t3 命令。")


def issue_bearer_token(ttl: str = "10m", label: str = "herdr-t3-bridge") -> str:
    try:
        proc = subprocess.run(
            [_t3_bin(), "auth", "session", "issue", "--token-only", "--ttl", ttl, "--label", label],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise T3RpcError(f"无法签发 T3 本地会话令牌: {exc}") from exc
    token = proc.stdout.strip()
    if proc.returncode != 0 or not token:
        raise T3RpcError(f"签发 T3 令牌失败: {proc.stderr.strip() or proc.stdout.strip()}")
    return token


def request_ws_ticket(origin: str, bearer_token: str) -> str:
    req = urllib.request.Request(
        f"{origin}/api/auth/websocket-ticket/rpc",
        method="POST",
        headers={"Authorization": f"Bearer {bearer_token}", "Content-Length": "0"},
        data=b"",
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
            ticket = str(payload.get("ticket") or "")
            if not ticket:
                raise T3RpcError("T3 未返回 wsTicket。")
            return ticket
    except Exception as exc:
        raise T3RpcError(f"获取 T3 WebSocket ticket 失败: {exc}") from exc


class _MinimalWebSocket:
    """Zero-dependency RFC 6455 client over plain TCP socket (localhost)."""

    def __init__(self, url: str, timeout: float = 15.0) -> None:
        parsed = urllib.parse.urlparse(url)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or (443 if parsed.scheme == "wss" else 80)
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.sock.settimeout(timeout)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(req.encode("ascii"))
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise T3RpcError("T3 WebSocket 握手被关闭。")
            buf += chunk
        header, rest = buf.split(b"\r\n\r\n", 1)
        status_line = header.split(b"\r\n", 1)[0]
        if b"101 " not in status_line:
            raise T3RpcError(f"T3 WebSocket 握手失败: {status_line.decode('ascii', errors='replace')}")
        self._buf = bytearray(rest)

    def send_text(self, text: str) -> None:
        data = text.encode("utf-8")
        mask = os.urandom(4)
        hdr = bytearray([0x81])
        n = len(data)
        if n < 126:
            hdr.append(0x80 | n)
        elif n < 65536:
            hdr.append(0x80 | 126)
            hdr.extend(struct.pack("!H", n))
        else:
            hdr.append(0x80 | 127)
            hdr.extend(struct.pack("!Q", n))
        hdr.extend(mask)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
        self.sock.sendall(bytes(hdr) + masked)

    def _read_exact(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise T3RpcError("T3 WebSocket 连接已断开。")
            self._buf.extend(chunk)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def recv_text(self) -> str:
        while True:
            b1, b2 = self._read_exact(2)
            opcode = b1 & 0x0F
            masked = bool(b2 & 0x80)
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._read_exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._read_exact(8))[0]
            mask = self._read_exact(4) if masked else b""
            payload = self._read_exact(length)
            if masked:
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            if opcode == 0x8:
                raise T3RpcError("T3 WebSocket 已关闭。")
            if opcode == 0x9:
                # Pong
                self.sock.sendall(bytes([0x8A, 0x80]) + os.urandom(4))
                continue
            if opcode == 0x1:
                return payload.decode("utf-8", errors="replace")

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


class T3Client:
    """High-level RPC client for managing T3 projects, the `herdr` ACP provider, and imported threads."""

    def __init__(self, timeout: float = 15.0) -> None:
        self.timeout = timeout
        self._ws: _MinimalWebSocket | None = None
        self._req_seq = 0

    def connect(self) -> None:
        if self._ws is not None:
            return
        origin = read_t3_origin()
        token = issue_bearer_token()
        ticket = request_ws_ticket(origin, token)
        ws_url = (
            origin.replace("http://", "ws://", 1).replace("https://", "wss://", 1)
            + f"/ws?wsTicket={urllib.parse.quote(ticket)}"
            + "&orchestrationProtocol=2&clientSurface=cli&clientAppVersion=0.1.13&clientCapabilities=httpUsageLimitSources"
        )
        self._ws = _MinimalWebSocket(ws_url, timeout=self.timeout)

    def close(self) -> None:
        if self._ws is not None:
            self._ws.close()
            self._ws = None

    def __enter__(self) -> T3Client:
        self.connect()
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()

    def rpc(self, tag: str, payload: dict[str, Any]) -> Any:
        self.connect()
        assert self._ws is not None
        self._req_seq += 1
        req_id = str(self._req_seq)
        self._ws.send_text(
            json.dumps({"_tag": "Request", "id": req_id, "tag": tag, "payload": payload, "headers": []})
        )
        while True:
            raw = self._ws.recv_text()
            msg = json.loads(raw)
            items = msg if isinstance(msg, list) else [msg]
            for item in items:
                if not isinstance(item, dict):
                    continue
                if item.get("_tag") == "Ping":
                    self._ws.send_text(json.dumps({"_tag": "Pong"}))
                    continue
                if str(item.get("requestId")) != req_id:
                    continue
                exit_obj = item.get("exit") or {}
                if exit_obj.get("_tag") == "Success":
                    return exit_obj.get("value")
                causes = exit_obj.get("cause") or []
                raise T3RpcError(f"T3 RPC `{tag}` 失败: {json.dumps(causes, ensure_ascii=False)[:400]}")

    def get_settings(self) -> dict[str, Any]:
        val = self.rpc("server.getSettings", {})
        return val if isinstance(val, dict) else {}

    def get_config(self) -> dict[str, Any]:
        val = self.rpc("server.getConfig", {})
        return val if isinstance(val, dict) else {}

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        val = self.rpc("server.updateSettings", {"patch": patch})
        return val if isinstance(val, dict) else {}

    def ensure_herdr_provider(
        self,
        *,
        instance_id: str = DEFAULT_PROVIDER_INSTANCE_ID,
        display_name: str = DEFAULT_PROVIDER_DISPLAY_NAME,
        command_path: str = DEFAULT_ACP_BIN,
    ) -> bool:
        """Ensure the local `herdr` ACP provider instance is registered in T3."""
        settings = self.get_settings()
        instances = dict(settings.get("providerInstances") or {})
        existing = instances.get(instance_id)
        desired = {
            "driver": "acpRegistry",
            "displayName": display_name,
            "enabled": True,
            "config": {
                "source": "local",
                "enabled": True,
                "commandPath": os.path.expanduser(command_path),
                "commandArgs": [],
            },
        }
        changed = existing != desired
        if changed:
            instances[instance_id] = desired
            self.update_settings({"providerInstances": instances})
        return changed

    def remove_herdr_provider(self, instance_id: str = DEFAULT_PROVIDER_INSTANCE_ID) -> bool:
        settings = self.get_settings()
        instances = dict(settings.get("providerInstances") or {})
        if instance_id not in instances:
            return False
        del instances[instance_id]
        self.update_settings({"providerInstances": instances})
        return True

    def ensure_agy_quota_source(
        self,
        *,
        source_id: str = DEFAULT_AGY_QUOTA_SOURCE_ID,
        label: str = "Antigravity",
        url: str = DEFAULT_AGY_QUOTA_URL,
    ) -> bool:
        """Register local Antigravity HTTP quota source into T3 `usageLimitSources`."""
        settings = self.get_settings()
        sources = dict(settings.get("usageLimitSources") or {})
        existing = sources.get(source_id)
        desired = {
            "kind": "http",
            "label": label,
            "url": url,
            "managementKey": "",
            "enabled": True,
        }
        changed = existing != desired
        if changed:
            sources[source_id] = desired
            self.update_settings({"usageLimitSources": sources})
        return changed

    def remove_agy_quota_source(self, source_id: str = DEFAULT_AGY_QUOTA_SOURCE_ID) -> bool:
        settings = self.get_settings()
        sources = dict(settings.get("usageLimitSources") or {})
        if source_id not in sources:
            return False
        self.update_settings({"usageLimitSources": {source_id: None}})
        return True

    def list_acp_sessions(self, project_id: str, instance_id: str = DEFAULT_PROVIDER_INSTANCE_ID) -> dict[str, Any]:
        val = self.rpc(
            "server.listAcpRegistrySessions",
            {"instanceId": instance_id, "projectId": project_id},
        )
        return val if isinstance(val, dict) else {}

    def import_acp_session(
        self,
        *,
        project_id: str,
        session_id: str,
        title: str | None = None,
        updated_at: str | None = None,
        instance_id: str = DEFAULT_PROVIDER_INSTANCE_ID,
        wait_ready_sec: float = 8.0,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "instanceId": instance_id,
            "projectId": project_id,
            "sessionId": session_id,
        }
        if title:
            payload["title"] = title
        if updated_at:
            payload["updatedAt"] = updated_at

        deadline = time.monotonic() + wait_ready_sec
        while True:
            try:
                val = self.rpc("server.importAcpRegistrySession", payload)
                return val if isinstance(val, dict) else {}
            except T3RpcError as exc:
                msg = str(exc)
                # Right after registering the provider for the first time, T3 runs its async probe (~100ms-1s)
                if ("session_resume_unsupported" in msg or "instance_not_found" in msg) and time.monotonic() < deadline:
                    time.sleep(0.4)
                    continue
                raise

    def archive_thread(self, thread_id: str) -> None:
        import uuid

        self.rpc(
            "orchestration.dispatchCommand",
            {
                "type": "thread.archive",
                "commandId": str(uuid.uuid4()),
                "threadId": thread_id,
                "createdAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            },
        )

    def rename_thread(self, thread_id: str, title: str) -> None:
        import uuid

        self.rpc(
            "orchestration.dispatchCommand",
            {
                "type": "thread.metadata.update",
                "commandId": str(uuid.uuid4()),
                "threadId": thread_id,
                "title": title,
            },
        )


def list_t3_projects() -> list[dict[str, str]]:
    """Read active T3 projects directly from T3's read-only SQLite projection."""
    db_path = os.path.expanduser("~/.t3/userdata/statev2.sqlite")
    if not os.path.isfile(db_path):
        return []
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=3)
    try:
        rows = con.execute(
            "SELECT project_id, title, workspace_root FROM projection_projects WHERE deleted_at IS NULL AND archived_at IS NULL"
        ).fetchall()
        return [{"project_id": r[0], "title": r[1], "workspace_root": r[2]} for r in rows]
    finally:
        con.close()


def ensure_t3_project(folder: str, title: str) -> str:
    """Return existing T3 project_id for `folder`, or create it via `t3 project add`."""
    norm = folder.rstrip("/") or "/"
    for proj in list_t3_projects():
        if (proj["workspace_root"].rstrip("/") or "/") == norm:
            return proj["project_id"]

    proc = subprocess.run(
        [_t3_bin(), "project", "add", "--title", title or os.path.basename(norm) or "Herdr", norm],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
    )
    if proc.returncode != 0:
        raise T3RpcError(f"创建 T3 项目失败: {proc.stderr.strip() or proc.stdout.strip()}")

    # Re-read project_id from SQLite (or parse stdout `Added project <uuid> ...`)
    for proj in list_t3_projects():
        if (proj["workspace_root"].rstrip("/") or "/") == norm:
            return proj["project_id"]
    for tok in proc.stdout.split():
        if len(tok) == 36 and tok.count("-") == 4:
            return tok
    raise T3RpcError(f"无法确认新建 T3 项目 ID: {proc.stdout.strip()}")
