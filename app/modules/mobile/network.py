"""仅电脑控制台按需读取 Tailscale 状态，不启动转发或返回设备清单。"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess

from .gateway import PORT, checked_origin


def describe_network(status, serve):
    node = status.get("Self") or {}
    health = " ".join(status.get("Health") or []).lower()
    if "coordination server" in health or "fetch control key" in health:
        return {
            "message": "电脑无法同步 Tailscale 设备列表。请检查网络能否访问登录与协调服务，切换网络后再检查。"
        }
    if status.get("BackendState") != "Running" or not node.get("Online"):
        return {"message": "电脑尚未在线，请在 Tailscale 登录并连接手机所在的私人网络。"}
    name = (node.get("DNSName") or "").lower().rstrip(".")
    try:
        origin = checked_origin("https://" + name)
    except ValueError:
        return {"message": "电脑已在线。请检查 Tailscale 的 MagicDNS 和 HTTPS 设置。"}
    host = name + ":443"
    configs = [serve, *(serve.get("Foreground") or {}).values()]
    if any((config.get("AllowFunnel") or {}).get(host) for config in configs):
        return {"message": "当前地址启用了公网 Funnel，请先改为仅限私网的 Serve。"}
    handlers = [
        ((config.get("Web") or {}).get(host) or {}).get("Handlers", {}).get("/") for config in configs
    ]
    handler = next((item for item in handlers if item), {})
    if handler.get("Proxy", "").rstrip("/") in (f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}"):
        return {"message": "电脑已在线，私网转发已指向手机入口。请用手机浏览器验证访问。", "origin": origin}
    if handler:
        return {"message": "电脑已在线，但此 HTTPS 地址已用于其他服务。请先核对 Serve 配置。"}
    return {
        "message": f"电脑已在线，尚未配置转发。在电脑终端运行 tailscale serve {PORT}，按提示启用 HTTPS 并保持终端打开。"
    }


def check_network():
    exe = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Tailscale" / "tailscale.exe"
    if not exe.is_file():
        return {"message": "未找到 Tailscale 客户端。请检查安装位置，或选择「仅本机试用」。", "manual": True}

    def read(*args):
        result = subprocess.run(
            [str(exe), *args, "--json"],
            capture_output=True,
            timeout=3,
            check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return json.loads(result.stdout) or {}

    try:
        status = read("status")
        if not (status.get("Self") or {}).get("Online"):
            return describe_network(status, {})
        return describe_network(status, read("serve", "status"))
    except (OSError, subprocess.SubprocessError, ValueError, AttributeError, TypeError):
        return {"message": "暂时无法读取 Tailscale 状态，请检查客户端服务后重试。", "manual": True}
