"""桌面场景开关。自动判断只在用户选择自动模式时读取前台窗口。"""
from datetime import datetime
import sys
import time

from app.core.qt.qt_compat import QApplication, QTimer, QPoint

DAILY = "日常陪伴"
MEETING = "会议与演示"
GAME = "游戏模式"
REST = "安静休息"
FOCUS = "专注工作"
AUTO = "自动判断"


def foreground_mode():
    if sys.platform != "win32":
        return DAILY
    try:
        import win32api
        import win32gui
        import win32process
        import os
        hwnd = win32gui.GetForegroundWindow()
        if not hwnd or win32process.GetWindowThreadProcessId(hwnd)[1] == os.getpid():
            return DAILY
        title = win32gui.GetWindowText(hwnd).lower()
        if any(t in title for t in ("腾讯会议", "飞书会议", "zoom meeting", "google meet",
                                    "正在共享屏幕", "teams meeting", "屏幕共享", "幻灯片放映")):
            return MEETING
        bounds = win32api.GetMonitorInfo(win32api.MonitorFromWindow(hwnd, 2))["Monitor"]
        if (win32gui.GetClassName(hwnd) not in ("Progman", "WorkerW")
                and tuple(win32gui.GetWindowRect(hwnd)) == tuple(bounds)):
            return GAME
    except Exception:  # 窗口可能已被前台应用关闭。
        pass
    return DAILY


def safe_position(position, size, screens):
    if not screens:
        return position
    def clamp(rect):
        return QPoint(max(rect.left(), min(position.x(), rect.right() - size.width() + 1)),
                      max(rect.top(), min(position.y(), rect.bottom() - size.height() + 1)))
    return min((clamp(r) for r in screens), key=lambda p: (p - position).manhattanLength())


class CompanionModes:
    def _init_modes(self):
        self._privacy = False
        self._mode = None
        self._mode_hidden = False
        self._auto_scene = QTimer(self)
        self._auto_scene.setInterval(2500)
        self._auto_scene.timeout.connect(self._check_scene)
        self._mode_actions = {}
        menu = self.tray.interaction.addMenu("陪伴模式")
        for mode in (DAILY, FOCUS, GAME, MEETING, REST, AUTO):
            action = menu.addAction(mode)
            action.setCheckable(True)
            action.triggered.connect(lambda _checked=False, name=mode: self._choose_mode(name))
            self._mode_actions[mode] = action
        self._choose_mode(self._setting("desktop_mode", DAILY), save=False)
        self.pet.drag_finished.connect(self._save_pet_position)
        app = QApplication.instance()
        if app:
            app.screenRemoved.connect(self._restore_pet_position)

    def _save_pet_position(self):
        self._restore_pet_position(saved=False)
        self.settings_store.set("last_pet_xy", [self.pet.x(), self.pet.y()])

    def _restore_pet_position(self, *_args, saved=True):
        pos = self.pet.pos()
        coords = self.settings_store.get("last_pet_xy", None)
        if saved and isinstance(coords, list) and len(coords) == 2 and all(
                isinstance(x, int) and abs(x) < 1000000 for x in coords):
            pos = QPoint(*coords)
        self.pet.move(safe_position(pos, self.pet.size(),
                                    [s.availableGeometry() for s in QApplication.screens()]))

    def _choose_mode(self, value, save=True):
        if value not in self._mode_actions:
            value = DAILY
        if save:
            self.settings_store.set("desktop_mode", value)
        self._selected_mode = value
        for name, action in self._mode_actions.items():
            action.setChecked(value == name)
        if value == AUTO:
            self._auto_scene.start()
        else:
            self._auto_scene.stop()
        self._check_scene()

    def _check_scene(self):
        mode = foreground_mode() if self._selected_mode == AUTO else self._selected_mode
        if mode == MEETING and self._selected_mode == AUTO:
            # 共享中切到其他窗口不能自动打开麦克风。
            self._choose_mode(MEETING)
            self.tray.notify("已进入会议模式", "结束后请在桌面交互菜单恢复陪伴模式。")
            return
        if mode == self._mode:
            return
        first = self._mode is None
        was_rest = self._mode == REST
        self._mode = mode
        private = mode in (GAME, MEETING, REST)
        changed = self._privacy != private
        self._privacy = private
        self.pet.private_mode = private
        self.alarm.set_quiet(private)
        if self.tts is not None:
            self.tts.silent_mode = private
        cw = self._chat_window
        if cw is not None:
            cw.silent_mode = private
            cw.meeting_mode = mode == MEETING
        if private:
            self._close_wake()
            if cw is not None and cw._mic_busy:
                cw.cancel_microphone()
                self._desktop_recording = False
            self._silence()
            self.pet._hide_bubble()
            self.pet.toggle_chat_input(False)
            if mode == MEETING and cw is not None:
                cw._close_confirm_box()
                if cw._memory_dlg is not None:
                    cw._memory_dlg.hide()
                cw.hide()
            if mode == MEETING and getattr(self, "_temporary", None):
                self._temporary.close()
        elif changed and not first:
            self._configure_wake()
        if mode == REST or was_rest:
            self._note_interaction()
            self.pet._animate("set_sleep" if mode == REST else "set_wake")
        if mode == GAME:
            self._mode_hidden = first or self.pet.isVisible()
            self.pet.hide()
        elif self._mode_hidden:
            self._mode_hidden = False
            self.pet.show()

    def _quiet_for_remark(self):
        if getattr(self, "_mode", DAILY) != DAILY:
            return True
        now = datetime.now()
        if self._setting("quiet_night", False) and (now.hour >= 22 or now.hour < 6):
            return True
        record = getattr(self.state, "feedback_ledger", {})
        record = record.get("proactive", {}) if isinstance(record, dict) else {}
        limit = self._setting("daily_remark_limit", 6)
        if not limit:
            return True
        if record.get("day") != now.date().isoformat():
            return False
        if record.get("count", 0) >= limit:
            return True
        if record.get("unanswered", 0) >= 2:
            return time.time() - record.get("last_remark", 0) < 90 * 60
        return False
