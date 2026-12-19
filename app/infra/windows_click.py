"""一次授权只对 F8 选中的前台窗口和客户区坐标有效。"""
from __future__ import annotations

import ctypes as ct
import os
from ctypes import wintypes as wt
from dataclasses import dataclass


@dataclass(frozen=True)
class Target:
    window: int
    root: int
    pid: int
    screen: tuple[int, int]
    client: tuple[int, int]


class WindowsClick:
    START, STOP = 1, 2
    WM_HOTKEY = 0x312

    def __init__(self):
        self.ui = ui = ct.WinDLL("user32", use_last_error=True)
        for func, result, *args in (
            (ui.GetForegroundWindow, wt.HWND),
            (ui.WindowFromPoint, wt.HWND, wt.POINT),
            (ui.GetAncestor, wt.HWND, wt.HWND, wt.UINT),
            (ui.GetWindowThreadProcessId, wt.DWORD, wt.HWND, ct.POINTER(wt.DWORD)),
            (ui.GetClassNameW, ct.c_int, wt.HWND, wt.LPWSTR, ct.c_int),
            (ui.ScreenToClient, wt.BOOL, wt.HWND, ct.POINTER(wt.POINT)),
            (ui.GetClientRect, wt.BOOL, wt.HWND, ct.POINTER(wt.RECT)),
            (ui.SendMessageTimeoutW, ct.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM,
             wt.UINT, wt.UINT, ct.POINTER(ct.c_size_t)),
        ):
            func.restype, func.argtypes = result, args

    def __enter__(self):
        if not self.ui.RegisterHotKey(None, self.START, 0x4000, 0x77):  # F8，无连发
            raise OSError("F8 已被占用，未启动点击")
        if not self.ui.RegisterHotKey(None, self.STOP, 0x4000, 0x1B):
            self.ui.UnregisterHotKey(None, self.START)
            raise OSError("无法注册 Esc 停止键，未启动点击")
        return self

    def __exit__(self, *_):
        for key in (self.START, self.STOP):
            self.ui.UnregisterHotKey(None, key)

    def command(self):
        msg = wt.MSG()
        start = False
        while self.ui.PeekMessageW(ct.byref(msg), None, self.WM_HOTKEY, self.WM_HOTKEY, 1):
            if msg.message != self.WM_HOTKEY or msg.wParam == self.STOP:
                return "stop"
            if msg.wParam == self.START:
                start = True
        if self.ui.GetAsyncKeyState(0x1B) & 0x8000:
            return "stop"
        return "start" if start else ""

    def target(self):
        ui = self.ui
        # 不接管已有拖拽，避免组合键改变点击语义。
        if any(ui.GetAsyncKeyState(k) & 0x8000 for k in (1, 2, 4, 16, 17, 18, 91, 92)):
            return None
        pt, rect, pid = wt.POINT(), wt.RECT(), wt.DWORD()
        if not ui.GetCursorPos(ct.byref(pt)):
            return None
        screen = (pt.x, pt.y)
        child = ui.WindowFromPoint(pt)
        root = ui.GetForegroundWindow()
        if not child or not root or ui.GetAncestor(child, 2) != root:
            return None
        cls = ct.create_unicode_buffer(128)
        if not ui.GetClassNameW(root, cls, len(cls)) or cls.value in {
            "Shell_TrayWnd", "Shell_SecondaryTrayWnd", "Progman", "WorkerW", "#32770",
        }:
            return None
        for window in (root, child):
            if not ui.GetWindowThreadProcessId(window, ct.byref(pid)) or pid.value in (0, os.getpid()):
                return None
        if not ui.ScreenToClient(child, ct.byref(pt)) or not ui.GetClientRect(child, ct.byref(rect)):
            return None
        if not (0 <= pt.x < min(32768, rect.right) and 0 <= pt.y < min(32768, rect.bottom)):
            return None
        return Target(child, root, pid.value, screen, (pt.x, pt.y))

    def click(self, target):
        # 仅向选定控件投递按下/释放，不向全局输入队列注入点击。
        if self.target() != target:
            return False
        x, y = target.client
        packed = x | (y << 16)
        send = self.ui.SendMessageTimeoutW
        down = send(target.window, 0x201, 1, packed, 0x23, 200, None)
        up = send(target.window, 0x202, 0, packed, 0x23, 200, None)
        return bool(down and up)
