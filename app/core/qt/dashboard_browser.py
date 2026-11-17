"""复用控制台页面并尽可能唤回对应浏览器窗口。"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request


def reuse_dashboard(base_url: str, page: str = "") -> bool:
    request = urllib.request.Request(base_url.rstrip("/") + "/api/desktop/navigate",
        data=json.dumps({"page": page or "today"}).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=1.5) as response:
            payload = json.load(response)
            reused = isinstance(payload, dict) and payload.get("reused") is True
    except (OSError, ValueError, urllib.error.URLError):
        return False
    if reused:
        focus_dashboard()
    return reused


def focus_dashboard():
    if sys.platform != "win32":
        return
    try:
        import win32con
        import win32gui
        matches = []
        def visit(handle, _):
            if win32gui.IsWindowVisible(handle) and "· 陪伴手账" in win32gui.GetWindowText(handle):
                matches.append(handle)
        win32gui.EnumWindows(visit, None)
        if matches:
            handle = matches[-1]
            if win32gui.IsIconic(handle):
                win32gui.ShowWindow(handle, win32con.SW_RESTORE)
            win32gui.SetForegroundWindow(handle)
    except Exception:
        pass
