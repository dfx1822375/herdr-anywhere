"""Read subscription limits from the native CLIs and Claude Code's status line."""
import json
import os
import re
from pathlib import Path
import select
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime


class Unavailable(Exception):
    pass


def window(used, reset):
    if type(used) not in (int, float) or not 0 <= used <= 100:
        return None
    return {"used": round(used, 2), "reset": reset if type(reset) in (int, float) and reset > 0 else None}


def iso_epoch(value):
    if not value:
        return None
    try:
        return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp())
    except (ValueError, OverflowError, OSError):
        return None


def codex_windows(limits):
    return {
        str(item["windowDurationMins"]): window(item.get("usedPercent"), item.get("resetsAt"))
        for item in (limits.get("primary"), limits.get("secondary"))
        if item and item.get("windowDurationMins") in (300, 10080)
    }


def agy_groups(data):
    groups = []
    for group in data:
        windows = {}
        for bucket in group["buckets"]:
            minutes = {"5h": "300", "weekly": "10080"}.get(bucket.get("window"))
            fraction = bucket.get("remaining_fraction")
            if minutes and type(fraction) in (int, float) and 0 <= fraction <= 1:
                windows[minutes] = window((1 - fraction) * 100, iso_epoch(bucket.get("reset_time")))
        if windows:
            groups.append({"name": group["name"], "windows": windows})
    return groups


def claude_windows(data):
    windows = {}
    rate = data.get("rate_limits") or {}
    for key, minutes in (("five_hour", "300"), ("seven_day", "10080")):
        fields = rate.get(key) or {}
        quota = window(fields.get("used_percentage"), fields.get("resets_at"))
        if quota:
            windows[minutes] = quota
    return windows


def command(name):
    found = shutil.which(name)
    if found:
        return found
    user_bin = Path.home() / ".local/bin" / name
    if user_bin.is_file() and os.access(user_bin, os.X_OK):
        return str(user_bin)
    versions = Path(os.getenv("NVM_DIR") or Path.home() / ".nvm") / "versions/node"
    bins = (path for path in versions.glob("v*/bin") if re.fullmatch(r"v\d+\.\d+\.\d+", path.parent.name))
    bins = sorted(bins, key=lambda path: tuple(map(int, path.parent.name[1:].split("."))), reverse=True)
    for directory in bins:
        if (directory / name).is_file() and os.access(directory / name, os.X_OK):
            os.environ["PATH"] = str(directory) + os.pathsep + os.environ.get("PATH", os.defpath)
            return str(directory / name)
    raise Unavailable(name + " 未安装或不在 PATH")


def read_codex():
    requests = [
        {"id": 1, "method": "initialize", "params": {"clientInfo": {"name": "herdr-quota", "version": "1"}}},
        {"method": "initialized"},
        {"id": 2, "method": "account/rateLimits/read"},
    ]
    with subprocess.Popen(
        [command("codex"), "app-server", "--listen", "stdio://"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
    ) as process:
        try:
            process.stdin.write(b"".join(json.dumps(item).encode() + b"\n" for item in requests))
            process.stdin.flush()
            deadline = time.monotonic() + 12
            pending = b""
            while select.select([process.stdout], [], [], max(0, deadline - time.monotonic()))[0]:
                block = os.read(process.stdout.fileno(), 65536)
                if not block or time.monotonic() >= deadline:
                    break
                *lines, pending = (pending + block).split(b"\n")
                for line in lines:
                    response = json.loads(line)
                    if response.get("id") != 2:
                        continue
                    if "error" in response:
                        raise Unavailable("Codex 查询失败，请确认当前用订阅账号登录")
                    return [{"windows": codex_windows(response["result"]["rateLimits"])}]
            raise Unavailable("Codex 未及时返回额度")
        finally:
            if process.poll() is None:
                process.kill()


def read_agy():
    result = subprocess.run([command("agy"), "usage", "--json"], capture_output=True, timeout=13, check=True)
    return agy_groups(json.loads(result.stdout)["command"]["data"]["groups"])


def claude_directory():
    return Path(os.getenv("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")


def write_json(path, data):
    # A concurrent status-line reader must see one complete sample.
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as out:
        temp = Path(out.name)
        try:
            json.dump(data, out)
            out.close()
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


def configure_claude():
    settings = claude_directory() / "settings.json"
    settings.parent.mkdir(parents=True, exist_ok=True)
    config = json.loads(settings.read_text()) if settings.exists() else {}
    status_line = {"type": "command", "command": shlex.join([
        sys.executable, str(Path(__file__).resolve()), "sample-claude",
    ])}
    if config.get("statusLine") == status_line:
        print("Claude Code 额度采样已启用")
        return
    if "statusLine" in config:
        raise Unavailable("已配置 Claude Code 状态栏。请将采样命令附加到现有状态栏脚本：" + status_line["command"])
    config["statusLine"] = status_line
    write_json(settings, config)
    print("Claude Code 额度采样已启用")


def sample_claude():
    windows = claude_windows(json.load(sys.stdin))
    if windows:
        write_json(claude_directory() / "herdr-quota.json", {
            "checkedAt": int(time.time()), "groups": [{"windows": windows}],
        })


def read_claude():
    result = subprocess.run([command("claude"), "auth", "status"], capture_output=True, timeout=6)
    auth = json.loads(result.stdout)
    if not auth.get("loggedIn"):
        raise Unavailable("Claude Code 尚未登录")
    path = claude_directory() / "herdr-quota.json"
    if path.is_file():
        return json.loads(path.read_text())
    if auth.get("authMethod") in ("oauth_token", "api_key", "api_key_helper", "third_party") and not auth.get("subscriptionType"):
        raise Unavailable("当前 Claude 登录未提供 5 小时和周限额")
    raise Unavailable("等待 Claude Code 会话返回额度数据")


def main(provider):
    try:
        if provider == "claude":
            return read_claude()
        groups = (read_codex if provider == "codex" else read_agy)()
        if not any(any(group["windows"].values()) for group in groups):
            raise Unavailable("当前账号未返回 5 小时或周限额")
        return {"checkedAt": int(time.time()), "groups": groups}
    except Unavailable as error:
        return {"error": str(error)}
    except subprocess.TimeoutExpired:
        return {"error": "查询超时，请重试"}
    except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError):
        return {"error": "无法读取额度，请检查 CLI 登录状态"}


if __name__ == "__main__":
    provider = sys.argv[1]
    if provider == "sample-claude":
        sample_claude()
    elif provider == "configure-claude":
        try:
            configure_claude()
        except Unavailable as error:
            sys.exit(str(error))
    elif provider in ("codex", "agy", "claude"):
        print(json.dumps(main(provider)))
