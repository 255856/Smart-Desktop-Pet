"""只注册用户指定的 Windows 组合键，按住说话时才检查该键是否释放。"""
import os
from ctypes import wintypes

from app.core.qt.qt_compat import QApplication, QtCore, QTimer


def parse_shortcut(text):
    parts = [p.strip().upper() for p in text.split("+")]
    modifiers = {"CTRL": 2, "SHIFT": 4, "ALT": 1}
    keys = {"SPACE": 32, "ENTER": 13}
    key = parts.pop()
    if len(key) == 1 and key.isascii() and key.isalnum():
        keys[key] = ord(key)
    if not parts or len(parts) != len(set(parts)) or key not in keys or set(parts) - modifiers.keys():
        raise ValueError("请使用 Ctrl、Alt、Shift 加字母、数字、Space 或 Enter")
    return sum(modifiers[m] for m in parts), keys[key]


class DesktopHotkeys(QtCore.QAbstractNativeEventFilter):
    def __init__(self, cancel_hold=None):
        super().__init__()
        self.cancel_hold = cancel_hold
        self.bindings = {}
        self.release = QTimer()
        self.release.setInterval(35)
        self.release.timeout.connect(self.check_release)
        self.user = None
        if os.name == "nt" and QApplication.platformName() == "windows":
            from ctypes import windll
            self.user = windll.user32
            QApplication.instance().installNativeEventFilter(self)

    def bind(self, items):
        self.clear()
        failed = []
        if self.user:
            for ident, (combo, down, up) in enumerate(items, 0x4A20):
                if not combo:
                    continue
                try:
                    flags, vk = parse_shortcut(combo)
                except ValueError:
                    failed.append(combo)
                    continue
                if self.user.RegisterHotKey(None, ident, flags | 0x4000, vk):
                    self.bindings[ident] = (vk, down, up)
                else:
                    failed.append(combo)
        return failed

    def nativeEventFilter(self, event_type, message):
        if bytes(event_type) == b"windows_dispatcher_MSG" and message:
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == 0x312 and msg.wParam in self.bindings:
                ident = msg.wParam
                binding = self.bindings[ident]
                key, down, up = binding
                if up:
                    if self.release.isActive():
                        return True, 0
                    self.key, self.up = key, up
                    self.release.start()
                # 重设快捷键时，队列里的旧按下事件也要失效。
                def dispatch():
                    if self.bindings.get(ident) is binding and (not up or self.release.isActive()):
                        down()
                QTimer.singleShot(0, dispatch)
                return True, 0
        return False, 0

    def check_release(self):
        if not self.user.GetAsyncKeyState(self.key) & 0x8000:
            self.release.stop()
            self.up()

    def clear(self):
        if self.release.isActive():
            self.release.stop()
            if self.cancel_hold:
                self.cancel_hold()
        for ident in self.bindings:
            self.user.UnregisterHotKey(None, ident)
        self.bindings.clear()

    def close(self):
        self.clear()
        if self.user:
            QApplication.instance().removeNativeEventFilter(self)
            self.user = None
