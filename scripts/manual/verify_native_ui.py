"""在隔离数据中用 Windows 鼠标键盘验证实际 Qt 窗口。"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]

# 长台词气泡：验证桌宠窗内的限宽换行。
# 气泡几何只有原生平台才能量准（offscreen 的字体度量与真实桌面不同）。
LONG_BUBBLE_TEXT = ("这是一段用来验证桌宠气泡限宽换行的长台词，"
                    "需要完整显示在桌宠窗里面，不能被窗体裁掉，否则就只剩中间一条了。")


def write_json(path, value):
    pending = path.with_suffix(".tmp")
    pending.write_text(json.dumps(value, ensure_ascii=False), "utf-8")
    for attempt in range(6):
        try:
            pending.replace(path)
            return
        except PermissionError:
            if attempt == 5:
                raise
            time.sleep(.01)


def child(run_dir, output):
    import faulthandler
    faulthandler.enable()
    sys.path.insert(0, str(ROOT))
    os.chdir(run_dir)
    os.environ["DESKTOP_PET_TOKEN_LEDGER"] = str(run_dir / "usage.jsonl")
    os.environ["DESKTOP_PET_LEGACY_PACKAGES"] = "1"
    os.environ.pop("QT_QPA_PLATFORM", None)
    from app.core.dependencies import enable_legacy_packages
    enable_legacy_packages(ROOT)
    from app.core.platform.msvc_runtime import preload_system_msvc_runtime
    preload_system_msvc_runtime()
    from app.core.qt.qt_compat import QApplication, QSettings, QTimer, QPushButton, QMenu, QObject, QEvent
    from PyQt5.QtCore import qInstallMessageHandler
    def qt_message(kind, context, message):
        print("Qt:", message, flush=True)
        if "out of range" in message:
            import traceback
            traceback.print_stack(limit=6)
    qInstallMessageHandler(qt_message)
    from app.core.configuration.config import CharacterConfig, LLMConfig, ChatConfig
    from app.ui.chat_window import ChatWindow
    from app.ui.pet_window import PetWindow
    from app.ui.alarm_window import AlarmWindow
    from app.ui.theme_manager import install_theme
    from app.modules.pet.works import Item, ItemStore

    QSettings.setDefaultFormat(QSettings.IniFormat)
    QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, str(run_dir / "qt"))
    app = QApplication([])
    import ctypes
    ctypes.windll.user32.LoadKeyboardLayoutW("00000409", 1)
    app.setQuitOnLastWindowClosed(False)
    native_events = []
    class InputLog(QObject):
        def eventFilter(self, obj, event):
            if event.type() in (QEvent.MouseButtonPress, QEvent.KeyPress):
                native_events.append([type(obj).__name__, obj.objectName(), event.type(), getattr(event, "text", lambda: "")()])
            return False
    input_log = InputLog(app)
    app.installEventFilter(input_log)
    assert app.platformName() == "windows", app.platformName()
    theme = install_theme("light")
    pet = PetWindow(  scale=.35, always_on_top=False)
    from app.modules.pet.state import PetState
    pet.attach_state(PetState(strength=62.0, strength_food=78.0,
                               strength_drink=35.0, feeling=48.0))
    pet.pet_name_fn = lambda: "界面验收"
    pet.companion_snapshot_fn = lambda: {"pet": {"level": 2, "money": 100, "feeling": 80, "strength_food": 75}}
    pet.notification_summary_fn = lambda: {"counts": {"unread": 1}, "items": [{"title": "本地测试提醒"}]}
    events = []
    tray_state = {}
    checked = [False]
    pet.checkin_status_fn = lambda: checked[0]
    def checkin():
        checked[0] = True
        events.append("checkin")
    pet.checkin_requested.connect(checkin)
    pet.inbox_requested.connect(lambda: events.append("inbox"))
    pet.game_requested.connect(lambda value: events.append("game:" + value))
    print("Creating native ChatWindow", flush=True)
    class OfflineAgent:
        thread_id = "native-isolated"
        def run_sync_streaming(self, messages, *, context, cancel_check, on_event, plan):
            from app.agents.runtime.events import AgentEvent
            for text in ("隔离", "流式回复"):
                if cancel_check():
                    break
                on_event(AgentEvent("text", context.run_id, {"text": text}))
                time.sleep(.08)
            on_event(AgentEvent("completed", context.run_id,
                {"status": "cancelled" if cancel_check() else "chat", "text": "隔离流式回复"}))
        def close(self):
            pass
    ChatWindow._create_chat_agent = lambda self, prompt: OfflineAgent()
    chat = ChatWindow(LLMConfig(base_url="http://127.0.0.1:1/v1", api_key="native-test", timeout=2),
                      CharacterConfig(name="界面验收"),  asr_enabled=False,
                      cfg_path=str(run_dir / "config.yaml"), cwd=str(run_dir),
                      chat_cfg=ChatConfig(request_timeout_s=3))
    print("ChatWindow ready", flush=True)
    chat.chat_store.add("user", "native-history-marker")
    # 长消息：验证用户气泡去掉固定宽度之后仍然会自然换行、不会顶出窗口
    chat.chat_store.add("user", "这是一条比较长的用户消息，用来验证气泡跟着内容宽度走之后，"
                                "长消息仍然会自然换行、不会被挤出窗口。" * 2)
    chat._load_history()
    print("History ready", flush=True)
    pet.chat_requested.connect(lambda: (chat.show(), chat.raise_(), chat.activateWindow()))
    alarm = AlarmWindow("仅本机测试：休息一下，喝点水。", "界面验收")
    print("Alarm ready", flush=True)
    alarm.dismissed.connect(lambda: events.append("alarm:done"))
    alarm.snoozed.connect(lambda ms: events.append("alarm:snooze:" + str(ms)))
    chat.resize(760, 640)
    chat.move(160, 90)
    chat.show()
    print("Chat shown", flush=True)
    pet.move(1050, 180)
    pet.show()
    pet.food_store = ItemStore(items=[Item(name="测试饮水", type="Drink", price=0)])
    pet.food_selected.connect(lambda value: events.append("food:" + value))
    print("Pet shown", flush=True)
    chat.activateWindow()
    command_seq = [0]

    def control(widget):
        top = widget.window()
        pos = widget.mapTo(top, widget.rect().center())
        return {"hwnd": int(top.winId()), "pos": [pos.x(), pos.y()],
                "size": [top.width(), top.height()], "enabled": widget.isEnabled()}

    def focus_chain():
        """聊天窗里的 Tab 顺序（focus chain）。"""
        def label_of(widget):
            # 不同控件有的是方法有的不是（QFrame 没有 text()），逐个试着取
            for name in ("accessibleName", "text", "objectName"):
                value = getattr(widget, name, None)
                if value is None:
                    continue
                try:
                    value = value() if callable(value) else value
                except Exception:  # noqa: BLE001
                    continue
                if value:
                    return value
            return type(widget).__name__

        order = []
        widget = chat.nextInFocusChain()
        while widget is not None and widget is not chat and len(order) < 80:
            if chat.isAncestorOf(widget):
                order.append({"label": label_of(widget), "class": type(widget).__name__})
            widget = widget.nextInFocusChain()
        return order

    def bubble_state():
        """气泡与尖角的几何（原生平台下核对是否越界、尖角是否居中）。"""
        if not pet._bubble_label.isVisible():
            return None
        label = pet._bubble_label.geometry()
        tail = pet._bubble_tail.geometry()
        return {
            "label": [label.x(), label.y(), label.width(), label.height()],
            "tail": [tail.x(), tail.y(), tail.width(), tail.height()],
        }

    def update():
        command_path = run_dir / "command.json"
        if command_path.exists():
            command = json.loads(command_path.read_text("utf-8"))
            if command["seq"] > command_seq[0]:
                command_seq[0] = command["seq"]
                action = command["action"]
                if action == "theme":
                    theme.set_mode(command["value"])
                elif action == "avatar":
                    from app.core.qt.qt_compat import QColor, QPixmap
                    from app.core.configuration.config import Config
                    from app.ui.ui_controller import UIController
                    source = run_dir / "assets/avatars/presets" / (command["value"] + ".png")
                    source.parent.mkdir(parents=True, exist_ok=True)
                    pixmap = QPixmap(64, 64)
                    pixmap.fill(QColor(command["value"]))
                    assert pixmap.save(str(source))
                    controller = UIController.__new__(UIController)
                    QObject.__init__(controller)
                    controller.root = run_dir
                    controller.cfg = Config()
                    controller._chat_window = chat
                    controller._on_bot_avatar_changed(str(source))
                elif action == "voice-service":
                    chat.set_voice_service_enabled(command["value"])
                elif action == "resize":
                    chat.resize(*command["value"])
                elif action == "alarm":
                    alarm.move(550, 350)
                    alarm.show_alarm("仅本机测试：休息一下，喝点水。", "界面验收", sound=False)
                elif action == "panel-edge":
                    pet._show_pet_panel(app.primaryScreen().availableGeometry().bottomRight())
                elif action == "bubble":
                    pet.show_bubble(command["value"], duration_ms=30000)
                elif action == "bubble-hide":
                    pet._hide_bubble()
                elif action == "focus":
                    # 键盘验收：把焦点放到指定控件上，截图里能看到焦点框
                    target = {"chat.input": chat.input_edit,
                              "chat.upload": chat.upload_btn,
                              "chat.media": chat.media_btn,
                              "chat.mic": chat.mic_btn,
                              "chat.send": chat.send_btn}.get(command["value"])
                    if target is not None:
                        target.setFocus()
                elif action == "status-bar":
                    pet.toggle_status_bar(bool(command["value"]))
                elif action == "tray-menu":
                    # 托盘菜单：真在托盘图标位置弹出（截图能看见），互斥走真控制器
                    from app.core.qt.tray import TrayController
                    from app.ui.ui_controller import UIController
                    if "controller" not in tray_state:
                        controller = UIController.__new__(UIController)
                        QObject.__init__(controller)
                        controller.tray = TrayController("界面验收 · 桌面宠物")
                        controller.pet = pet
                        controller.pet.visibility_changed.connect(
                            controller._refresh_tray_visibility)
                        tray_state["controller"] = controller
                    controller = tray_state["controller"]
                    controller._refresh_tray_visibility()
                    menu = controller.tray.tray.contextMenu()
                    menu.popup(controller.tray.tray.geometry().bottomLeft())
                elif action == "capture":
                    for name, window in (("chat", chat), ("pet", pet), ("alarm", alarm), ("panel", getattr(pet, "_companion_panel", None))):
                        if window and window.isVisible():
                            window.grab().save(str(output / (command["value"] + "-" + name + ".png")))
                    for menu_window in app.topLevelWidgets():
                        if isinstance(menu_window, QMenu) and menu_window.isVisible():
                            menu_window.grab().save(
                                str(output / (command["value"] + "-menu.png")))
                elif action == "quit":
                    chat._on_stop()
                    chat.runtime_service.close()
                    if chat._worker is not None:
                        chat._worker.wait(3000)
                    app.quit()
                    return
        controls = {}
        for name, widget in (("chat.input", chat.input_edit), ("chat.send", chat.send_btn),
                             ("chat.stop", chat.stop_btn), ("chat.history", chat.btn_history),
                             ("chat.more", chat.btn_more), ("chat.title", chat.title_label),
                             ("pet", pet)):
            if widget.isVisible():
                controls[name] = control(widget)
        dialog = getattr(chat, "_history_dialog", None)
        if dialog and dialog.isVisible():
            controls["history.search"] = control(dialog.search)
        panel = getattr(pet, "_companion_panel", None)
        if panel and panel.isVisible():
            bar = panel.tabs.tabBar()
            for i in range(bar.count()):
                entry = control(bar)
                p = bar.mapTo(panel, bar.tabRect(i).center())
                entry["pos"] = [p.x(), p.y()]
                controls[f"panel.tab:{i}"] = entry
            for b in panel.findChildren(QPushButton):
                if b.isVisible():
                    controls["panel:" + (b.accessibleName() or b.text())] = control(b)
        if alarm.isVisible():
            for b in alarm.findChildren(QPushButton):
                controls["alarm:" + b.text()] = control(b)
        for window in app.topLevelWidgets():
            if isinstance(window, QMenu) and window.isVisible():
                for action in window.actions():
                    entry = control(window)
                    entry["enabled"] = action.isEnabled()
                    p = window.actionGeometry(action).center()
                    entry["pos"] = [p.x(), p.y()]
                    controls["menu:" + action.text()] = entry
        bounds = app.primaryScreen().availableGeometry()
        write_json(run_dir / "state.json", {
            "seq": command_seq[0], "platform": app.platformName(), "controls": controls,
            "events": events, "history": len(chat.chat_store.all()), "generating": chat._generating,
            "draft": chat.input_edit.toPlainText(), "transcript": chat.chat_view.toPlainText(),
            "input_focus": chat.input_edit.hasFocus(), "native_events": native_events[-12:],
            "theme": theme.mode, "chat_size": [chat.width(), chat.height()],
            "history_text": dialog.content.toPlainText() if dialog and dialog.isVisible() else "",
            "history_search_text": dialog.search.text() if dialog and dialog.isVisible() else "",
            "panel_tab": panel.tabs.currentIndex() if panel else None,
            "panel_inside": bounds.contains(panel.frameGeometry()) if panel and panel.isVisible() else None,
            "avatar": chat._bot_avatar_path,
            "avatar_color": chat.avatar_label.pixmap().toImage().pixelColor(22, 22).name(),
            "voice_service": chat.char_cfg.voice_service_enabled,
            "mic_enabled": chat.mic_btn.isEnabled(),
            "bubble": bubble_state(),
            "focus_chain": focus_chain(),
        })
    timer = QTimer()
    timer.timeout.connect(update)
    timer.start(100)
    QTimer.singleShot(240000, app.quit)
    app.exec()
    timer.stop()
    app.removeEventFilter(input_log)
    app.removeEventFilter(theme)
    theme._timer.stop()
    for window in app.topLevelWidgets():
        window.close()
    pet._suspend_timers()
    if pet.renderer is not None:
        pet.renderer.shutdown()
    pet.deleteLater()
    chat.deleteLater()
    alarm.deleteLater()
    from PyQt5.QtCore import QCoreApplication
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    app.processEvents()
    print("Native UI cleanup complete", flush=True)


def drive(output):
    import ctypes
    ctypes.windll.user32.SetProcessDPIAware()
    import win32gui
    import win32process
    import win32con
    from pywinauto import mouse, keyboard
    from pywinauto.application import Application
    from PIL import ImageGrab
    output.mkdir(parents=True, exist_ok=True)
    foreground = win32gui.GetForegroundWindow()
    report = []
    with tempfile.TemporaryDirectory(prefix="pet-native-ui-") as temp:
        run_dir = Path(temp)
        env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
        env.pop("QT_QPA_PLATFORM", None)
        with (output / "native.log").open("w", encoding="utf-8") as log:
            child_python = os.environ.get("DESKTOP_PET_TEST_PYTHON", sys.executable)
            process = subprocess.Popen([child_python, str(Path(__file__).resolve()), "--child", str(run_dir), "--output", str(output)],
                                       env=env, cwd=temp, stdout=log, stderr=log, creationflags=subprocess.CREATE_NO_WINDOW)
            seq = 0
            last_snapshot = [{}]

            def state():
                if process.poll() is not None:
                    raise AssertionError(f"Qt 测试进程提前退出（{process.returncode}），查看 native.log")
                try:
                    last_snapshot[0] = json.loads((run_dir / "state.json").read_text("utf-8"))
                except (OSError, ValueError):
                    pass
                return last_snapshot[0]

            def wait(predicate, label, seconds=20):
                end = time.monotonic() + seconds
                while time.monotonic() < end:
                    value = state()
                    if predicate(value):
                        return value
                    time.sleep(.1)
                raise AssertionError(label + ": " + json.dumps(state(), ensure_ascii=False)[:1800])

            def command(action, value=None):
                nonlocal seq
                seq += 1
                write_json(run_dir / "command.json", {"seq": seq, "action": action, "value": value})
                return wait(lambda s: s.get("seq") == seq, action)

            def position(name):
                s = wait(lambda s: name in s.get("controls", {}), "找不到 " + name)
                c = s["controls"][name]
                origin = win32gui.ClientToScreen(c["hwnd"], (0, 0))
                rect = win32gui.GetClientRect(c["hwnd"])
                return tuple(round(origin[i] + c["pos"][i] * rect[i+2] / c["size"][i]) for i in (0, 1))

            def click(name, button="left"):
                point = position(name)
                entry = state()["controls"][name]
                window_pid = win32process.GetWindowThreadProcessId(entry["hwnd"])[1]
                if not name.startswith("menu:"):
                    win32gui.SetWindowPos(entry["hwnd"], win32con.HWND_TOPMOST, 0, 0, 0, 0, win32con.SWP_NOMOVE | win32con.SWP_NOSIZE)
                    try:
                        Application(backend="win32").connect(process=window_pid).window(handle=entry["hwnd"]).set_focus()
                    except Exception:
                        pass
                    time.sleep(.3)
                    point = position(name)
                hit = win32gui.WindowFromPoint(point)
                assert win32process.GetWindowThreadProcessId(hit)[1] == window_pid, "目标控件被其他窗口遮挡，停止输入"
                mouse.click(button=button, coords=point)
                time.sleep(.25)

            def type_text(value, target_name="chat.input"):
                # 连字符要用真实虚拟键发：走 unicode 包的 '-'(VK_OEM_MINUS) 会把
                # 紧接着的那个键一起吞掉（这台机器上 "-o" 会打成 "--"，
                # 结果 native-offline-check 少字母）。其余字符照旧用 unicode 包。
                for character in value:
                    target = state()["controls"][target_name]
                    target_pid = win32process.GetWindowThreadProcessId(target["hwnd"])[1]
                    foreground_pid = win32process.GetWindowThreadProcessId(win32gui.GetForegroundWindow())[1]
                    if foreground_pid != target_pid:
                        click(target_name)
                    assert win32process.GetWindowThreadProcessId(win32gui.GetForegroundWindow())[1] == target_pid, "测试窗口未获得焦点，停止键盘输入"
                    if character == "-":
                        keyboard.send_keys("{-}", vk_packet=False, pause=.02)
                    else:
                        keyboard.send_keys(character, pause=.02, vk_packet=True)
                    time.sleep(.03)

            try:
                wait(lambda s: s.get("platform") == "windows", "原生平台启动", 70)
                for color in ["#d05c76", "#4d7fcb"]:
                    command("avatar", color)
                    wait(lambda s: s.get("avatar_color") == color, "原生聊天头像未切换")
                assert "#4d7fcb.png" in (run_dir / "config.yaml").read_text("utf-8")
                report.append("连续切换头像后原生标题头像与气泡缓存更新，配置持久化")
                command("voice-service", False)
                wait(lambda s: s.get("voice_service") is False and s.get("mic_enabled") is False, "关闭语音后麦克风仍可使用")
                report.append("语音服务关闭后原生麦克风禁用，聊天文字输入保留")
                command("capture", "initial")
                # 用户气泡宽度：浅深两套都要看清（清屏之后就没有用户消息了）
                command("theme", "dark")
                command("capture", "initial-dark")
                command("theme", "light")
                click("chat.input")
                type_text("native-offline-check")
                wait(lambda s: s.get("draft") == "native-offline-check", "原生键盘输入")
                click("chat.send")
                wait(lambda s: "native-offline-check" in s.get("transcript", ""), "发送消息未上屏")
                wait(lambda s: s.get("history", 0) >= 2 and not s.get("generating"), "离线发送恢复", 35)
                assert state()["controls"]["chat.send"]["enabled"]
                assert "native-offline-check" in state()["transcript"]
                report.append("原生键盘输入、流式假回复和完成后恢复发送按钮")
                click("chat.input")
                type_text("native-unsent-draft")
                click("chat.history")
                click("history.search")
                type_text("native-history-marker", "history.search")
                wait(lambda s: "native-history-marker" in s.get("history_text", "") and "native-offline-check" not in s.get("history_text", ""), "历史搜索")
                keyboard.send_keys("{ESC}")
                wait(lambda s: "history.search" not in s.get("controls", {}), "关闭历史")
                assert state()["draft"] == "native-unsent-draft"
                before = state()["history"]
                click("chat.more")
                click("menu:清屏（保留历史）")
                wait(lambda s: "native-offline-check" not in s.get("transcript", ""), "清屏")
                assert state()["history"] == before
                report.append("历史弹窗搜索、Esc 关闭、草稿保留、更多菜单清屏保留数据库")
                command("resize", [520, 420])
                command("theme", "dark")
                assert state()["draft"] == "native-unsent-draft"
                command("capture", "dark-narrow")
                c = state()["controls"]["chat.input"]
                ImageGrab.grab(bbox=win32gui.GetWindowRect(c["hwnd"])).save(output / "native-chat-dark.png")
                command("theme", "light")
                command("resize", [760, 640])
                command("capture", "light-wide")
                report.append("窄窗、浅深主题往返、编辑内容保留、原生窗口截图")
                # 键盘验收：Tab 顺序 + 每一步都看得见焦点框
                command("focus", "chat.input")
                command("capture", "focus-input")
                command("focus", "chat.send")
                command("capture", "focus-send")
                command("theme", "dark")
                command("focus", "chat.input")
                command("capture", "focus-input-dark")
                command("focus", "chat.send")
                command("capture", "focus-send-dark")
                command("theme", "light")
                labels = [entry["label"] for entry in state().get("focus_chain", [])]
                wanted = ["chat_input", "添加附件", "生成媒体", "语音", "发送"]
                positions = [labels.index(name) for name in wanted]
                assert positions == sorted(positions), "Tab 顺序不对：" + str(labels)
                report.append("聊天窗 Tab 顺序：输入框 → 附件 → 生成 → 语音 → 发送")
                command("bubble", LONG_BUBBLE_TEXT)
                command("capture", "bubble-long")
                bubble = state()["bubble"]
                label, tail = bubble["label"], bubble["tail"]
                pet_width = state()["controls"]["pet"]["size"][0]
                assert label[0] >= 0, "气泡左边被切掉了"
                assert label[0] + label[2] <= pet_width, "气泡比桌宠窗还宽，会被裁掉"
                center_gap = abs((label[0] + label[2] / 2) - (tail[0] + tail[2] / 2))
                assert center_gap <= 2, "尖角没居中在气泡底边：偏移 %.1fpx" % center_gap
                command("bubble-hide")
                report.append("长台词气泡在桌宠窗内换行完整显示，尖角居中（偏移 %.1fpx）" % center_gap)
                # 气泡与状态栏的浅深两套（桌宠窗自身截图）
                command("theme", "dark")
                command("bubble", LONG_BUBBLE_TEXT)
                command("capture", "bubble-long-dark")
                command("bubble-hide")
                command("status-bar", True)
                command("capture", "status-dark")
                command("theme", "light")
                command("bubble", LONG_BUBBLE_TEXT)
                command("capture", "bubble-long-light")
                command("bubble-hide")
                command("status-bar", True)
                command("capture", "status-light")
                command("status-bar", False)
                report.append("桌宠气泡与状态栏浅深两套截图")
                # 托盘菜单：结构 + 显示/隐藏互斥（真在托盘图标位置弹出并截图）
                command("tray-menu")
                wait(lambda s: "menu:高级" in s.get("controls", {}), "托盘菜单没有弹出")
                menu_controls = {k: v for k, v in state()["controls"].items()
                                 if k.startswith("menu:") and k != "menu:"}
                top_items = [k[len("menu:"):] for k in menu_controls]
                assert len(top_items) <= 8, f"托盘顶层菜单项太多：{top_items}"
                assert "高级" in top_items, f"托盘菜单没有高级子菜单：{top_items}"
                assert menu_controls["menu:显示桌宠"]["enabled"] is False, \
                    "桌宠显示时「显示桌宠」不该可点"
                assert menu_controls["menu:隐藏桌宠"]["enabled"] is True, \
                    "桌宠显示时「隐藏桌宠」该可点"
                command("capture", "tray")
                keyboard.send_keys("{ESC}")
                report.append("托盘菜单：顶层 %d 项、高级子菜单、桌宠显示时「显示桌宠」灰掉"
                              % len(top_items))
                start = position("chat.title")
                mouse.press(coords=start)
                try:
                    for i in range(1, 11):
                        mouse.move(coords=(start[0] + i * 10, start[1] + i * 6))
                        time.sleep(.03)
                finally:
                    mouse.release(coords=(start[0] + 100, start[1] + 60))
                time.sleep(.4)
                assert position("chat.title")[0] > start[0] + 50
                report.append("原生拖动聊天标题栏")
                click("pet", "right")
                click("panel:每日签到 · +100 金币")
                wait(lambda s: "checkin" in s.get("events", []), "签到")
                assert not state()["controls"]["panel:今日已签到"]["enabled"]
                click("panel:测试饮水 · 免费")
                wait(lambda s: "food:测试饮水" in s.get("events", []), "面板直接喂食")
                for i in range(4):
                    click(f"panel.tab:{i}")
                    wait(lambda s: s.get("panel_tab") == i, "面板分类切换")
                    command("capture", f"panel-{i}")
                click("panel:打开收件箱")
                wait(lambda s: "inbox" in s.get("events", []), "消息入口")
                click("panel.tab:2")
                click("panel:五子棋")
                wait(lambda s: "game:gomoku" in s.get("events", []), "小游戏入口")
                click("panel:收起桌宠面板")
                command("panel-edge")
                wait(lambda s: s.get("panel_inside") is True, "面板限制在屏幕内")
                command("theme", "dark")
                command("capture", "panel-dark")
                keyboard.send_keys("{ESC}")
                wait(lambda s: "panel:收起桌宠面板" not in s.get("controls", {}), "Esc 收起面板")
                command("theme", "light")
                report.append("桌宠右键直接面板、四分类、直接喂食、签到禁用、消息和游戏、浅深主题、屏幕边界与 Esc")
                command("alarm")
                click("alarm:5 分钟后")
                wait(lambda s: "alarm:snooze:300000" in s.get("events", []), "稍后提醒")
                command("alarm")
                command("capture", "alarm")
                click("alarm:完成")
                wait(lambda s: "alarm:done" in s.get("events", []), "提醒完成")
                report.append("原生提醒窗稍后五分钟、重新显示和完成信号")
                write_json(output / "result.json", {"passed": True, "checks": report, "platform": "windows", "scope": "真实 Qt 窗口与原生输入；独立临时数据；不包含真实模型、Live2D、多屏和读屏"})
                (output / "failed-state.json").unlink(missing_ok=True)
            except Exception as exc:
                write_json(output / "failed-state.json", state())
                write_json(output / "result.json", {"passed": False, "checks": report, "error": str(exc)})
                raise
            finally:
                if process.poll() is None:
                    seq += 1
                    write_json(run_dir / "command.json", {"seq": seq, "action": "quit"})
                    try:
                        process.wait(timeout=8)
                    except subprocess.TimeoutExpired:
                        process.terminate()
                        process.wait(timeout=5)
                    if process.returncode:
                        write_json(output / "result.json", {"passed": False, "checks": report, "error": "测试进程退出异常：" + str(process.returncode)})
                        raise AssertionError("测试进程退出异常：" + str(process.returncode))
                try:
                    win32gui.SetForegroundWindow(foreground)
                except Exception:
                    pass
    print(json.dumps({"passed": True, "checks": report, "output": str(output)}, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--child", type=Path)
    parser.add_argument("--output", type=Path, default=ROOT / "tests/_artifacts/mail_native_20261104")
    args = parser.parse_args()
    if sys.platform != "win32":
        parser.error("需要 Windows 交互式桌面、PyQt5、pywinauto 和 Pillow")
    if args.child:
        child(args.child, args.output.resolve())
    else:
        drive(args.output.resolve())
