"""按功能合并的回归用例。"""
from __future__ import annotations

from pathlib import Path
import pytest
from tests.support.colors import _contrast_ratio
from app.core.qt.qt_compat import QPixmap, Qt
from app.ui.pet_window import PetWindow
import inspect
import sys


ROOT = Path(__file__).resolve().parents[2]


def test_bubble_geometry_never_exceeds_window():
    from app.ui.pet_window import bubble_geometry

    width, x = bubble_geometry(400, 477)
    assert width <= 400 - 24, "气泡比窗口还宽，会被裁掉"
    assert x >= 0, "左边距不能是负数（负数 = 左边被切）"

    width, x = bubble_geometry(400, 120)
    assert width == 120
    assert x == (400 - 120) // 2


@pytest.fixture
def pet_window(qapp, tmp_path):
    """真桌宠窗（空 sprite 目录 → 渲染器降级，不碰真实素材）。"""
    from app.core.pet_control import unregister_poke_handler
    from app.ui.pet_window import PetWindow

    pet = PetWindow(  scale=0.4)
    yield pet
    unregister_poke_handler(pet._emit_pat_from_console)
    pet.close()
    pet.deleteLater()   # 别在进程里留下隐藏的顶层 QWidget


@pytest.mark.parametrize("system_moves", [False, True])
def test_drag_threshold_moves_once_and_keeps_system_drag(pet_window, monkeypatch, system_moves):
    from types import SimpleNamespace
    from app.core.qt.qt_compat import QEvent, QMouseEvent, QPoint
    pet = pet_window
    moves, animations = [], []
    handle = SimpleNamespace(startSystemMove=lambda: system_moves)
    monkeypatch.setattr(pet, "windowHandle", lambda: handle)
    monkeypatch.setattr(pet, "move", moves.append)
    monkeypatch.setattr(pet, "_animate", animations.append)
    origin = pet.frameGeometry().topLeft()

    def event(kind, distance):
        pos = QPoint(50 + distance, 50)
        left = Qt.MouseButton.LeftButton
        button = Qt.MouseButton.NoButton if kind == QEvent.Type.MouseMove else left
        return QMouseEvent(kind, pos, origin + pos, button, left, Qt.KeyboardModifier.NoModifier)

    pet.mousePressEvent(event(QEvent.Type.MouseButtonPress, 0))
    pet.mouseMoveEvent(event(QEvent.Type.MouseMove, 4))
    assert not moves and not animations
    pet.mouseMoveEvent(event(QEvent.Type.MouseMove, 5))
    assert moves == ([] if system_moves else [origin + QPoint(5, 0)])
    pet.mouseMoveEvent(event(QEvent.Type.MouseMove, 12))
    assert moves == ([] if system_moves else [origin + QPoint(5, 0), origin + QPoint(12, 0)])
    pet.mouseReleaseEvent(event(QEvent.Type.MouseButtonRelease, 12))
    assert animations == ["start_drag", "end_drag"]
    assert not pet._dragging and not pet._system_moving


def test_bubble_geometry_never_exceeds_narrow_window():
    """极窄窗时上限也不能超过窗宽本身（否则照样被裁）。"""
    from app.ui.pet_window import bubble_geometry

    width, x = bubble_geometry(60, 200)
    assert width <= 60, "极窄窗也不能越界"
    assert x >= 0, "左边距不能是负数"


def test_bubble_stays_inside_pet_window(pet_window):
    """气泡是桌宠窗的子控件，比窗宽的部分会被父窗裁掉。

    38 个中文字的气泡原本宽 477px，桌宠窗只有 400px，长台词只剩中间一条。
    """
    pet = pet_window
    win_w = pet._window_size.width()

    pet.show_bubble("短")
    short_h = pet._bubble_label.height()

    pet.show_bubble("这是一段用来测试气泡限宽换行的中文台词" * 2)   # 19 字 × 2 = 38 字
    geo = pet._bubble_label.geometry()
    assert geo.left() >= 0, "气泡左边被切掉了"
    assert geo.right() < win_w, "气泡比桌宠窗还宽，会被裁掉"
    assert pet._bubble_label.wordWrap(), "气泡没开换行"
    assert pet._bubble_label.height() > short_h, "长台词没有折行"


def test_streaming_bubble_stays_inside_pet_window(pet_window):
    """流式气泡允许 120 字，同样不能超出桌宠窗。"""
    pet = pet_window
    win_w = pet._window_size.width()

    pet.show_streaming_bubble("流" * 120)
    geo = pet._bubble_label.geometry()
    assert geo.left() >= 0, "气泡左边被切掉了"
    assert geo.right() < win_w, "流式气泡比桌宠窗还宽，会被裁掉"


def test_bubble_tail_is_centered_under_bubble(pet_window):
    """尖角要居中贴在气泡底边。

    尖角是带 pixmap 的 QLabel：首次显示前 width() 还是 QLabel 默认的 100，
    按它居中会让尖角比气泡中心左偏 41.5px（截图里尖角落在气泡底边左侧 1/3 处）。
    """
    pet = pet_window
    pet.show_bubble("这是一段用来测试气泡限宽换行的中文台词" * 2)
    bubble = pet._bubble_label.geometry()
    tail = pet._bubble_tail.geometry()
    bubble_center = bubble.left() + bubble.width() / 2
    tail_center = tail.left() + tail.width() / 2
    assert abs(bubble_center - tail_center) <= 2, (
        "尖角没居中在气泡底边：气泡中心 %.1f，尖角中心 %.1f" % (bubble_center, tail_center))


def _composite_white(base: str, alpha: float) -> str:
    """白色按 alpha 压在底色上（状态栏的玻璃轨道就是这么来的）。"""
    text = base.lstrip("#")
    out = []
    for index in (0, 2, 4):
        value = int(text[index:index + 2], 16)
        out.append(round(alpha * 255 + (1 - alpha) * value))
    return "#%02X%02X%02X" % tuple(out)


def test_status_bar_panel_rgba_follows_theme_in_dark(qapp):
    """状态栏面板的 rgba 在深色下要换成近黑半透明。

    删掉同值的 veil 之后，rgba(58,46,110,160) 在浅色表里唯一命中 overlay，
    深色下才会换成 rgba(27,26,25,160)：半透明观感保留、颜色跟随主题。
    """
    from app.core.qt.ui_theme import DARK
    from app.ui.theme_manager import install_theme

    manager = install_theme("dark")
    try:
        overlay = DARK["overlay"]
        assert manager.translate("background-color: rgba(58,46,110,160);") == (
            "background-color: rgba(%d,%d,%d,160);" % (
                int(overlay[1:3], 16), int(overlay[3:5], 16), int(overlay[5:7], 16)))
    finally:
        install_theme("light")


def test_meter_colors_are_visible_on_the_status_bar_track():
    """四条状态色压在状态栏轨道上都要 ≥ 3:1（不然深浅两主题下都看不清）。"""
    from app.core.qt.ui_theme import DARK, LIGHT

    names = ("meter-strength", "meter-food", "meter-drink", "meter-feeling")
    for table in (LIGHT, DARK):
        track = _composite_white(table["overlay"], 26 / 255)
        for name in names:
            ratio = _contrast_ratio(table[name], track)
            assert ratio >= 3.0, f"{name} {table[name]} 压轨道 {track} 只有 {ratio:.2f}:1"


def test_pet_bubble_uses_theme_tokens():
    """桌宠气泡不能写死颜色：深色下要跟着主题变。"""
    src = (ROOT / "app/ui/pet_window.py").read_text("utf-8")
    for color in ("#28283c", "#e4dff5", "QColor(70, 60, 140, 50)"):
        assert color not in src, f"桌宠气泡还写着死色 {color}"
    for token in ("@bubble-bg", "@bubble-text", "@bubble-border"):
        assert token in src, f"气泡 QSS 缺令牌 {token}"


def test_pet_status_bar_uses_tokens():
    """状态栏文字与四条状态色都要跟主题走。"""
    src = (ROOT / "app/ui/pet_window.py").read_text("utf-8")
    assert "@veil-text" in src, "状态栏文字要跟主题走"
    for token in ("@meter-strength", "@meter-food", "@meter-drink", "@meter-feeling"):
        assert token in src, f"状态条缺令牌 {token}"


def test_status_bar_rows_show_numeric_values(pet_window):
    """状态栏每行末尾要有数值，光有色条看不出体力剩多少。"""
    from app.modules.pet.state import PetState

    pet = pet_window
    state = PetState(strength=42.0, strength_food=77.0,
                     strength_drink=13.0, feeling=58.0)
    pet.attach_state(state)
    # 状态栏是懒建的：显示的那一刻才要把当前数值刷出来
    pet.toggle_status_bar(True)

    values = getattr(pet, "_status_values", {})
    assert set(values) == {"strength", "food", "drink", "feeling"}, \
        "状态栏四行都要有数值标签"
    assert values["strength"].text() == "42"
    assert values["food"].text() == "77"
    assert values["drink"].text() == "13"
    assert values["feeling"].text() == "58"


def test_quick_chat_input_uses_tokens():
    """快捷输入框底色与字色都要跟主题走。"""
    src = (ROOT / "app/ui/pet_controls.py").read_text("utf-8")
    assert "@input-bg" in src, "快捷输入框底色要跟主题走"
    assert "color: @text" in src, \
        "快捷输入框要显式写字色（深色下不能继承浅色字压半透明白底）"


def test_bubble_paint_path_falls_back_when_token_is_missing(monkeypatch, pet_window):
    """令牌取不到时要回退，不能让异常冒进 Qt 事件循环（会直接干掉窗口）。"""
    from app.core.qt import ui_theme

    def _boom(*args, **kwargs):
        raise KeyError("未知界面令牌：bubble-bg")

    monkeypatch.setattr(ui_theme, "current_token", _boom)
    pet = pet_window
    pet.show_bubble("令牌取不到也不能崩")
    assert pet._bubble_label.text() == "令牌取不到也不能崩"


def test_tray_menu_is_compact_and_has_advanced_submenu():
    """开发类入口要收进高级子菜单，顶层菜单项不能一长串。"""
    src = (ROOT / "app/core/qt/tray.py").read_text("utf-8")
    assert "高级" in src, "开发类入口要收进高级子菜单"
    assert src.count("menu.addAction(") <= 8, "托盘菜单项还是太多"
    for action in ("act_trace", "act_memory", "act_demo"):
        assert f"menu.addAction(self.{action})" not in src, \
            f"{action} 要收进高级子菜单，不能留在顶层"


def test_tray_advanced_submenu_holds_dev_entries(qapp):
    """高级子菜单里放会话与诊断 / 管理长期记忆 / Live2D Demo 三项。"""
    from app.core.qt.tray import TrayController

    tray = TrayController("测试托盘")
    try:
        menu = tray.tray.contextMenu()
        top = [action.text() for action in menu.actions() if action.text()]
        assert "高级" in top, f"顶层菜单没有高级子菜单：{top}"
        assert len(top) <= 8, f"顶层菜单项还是太多：{top}"
        submenu = next(action.menu() for action in menu.actions()
                       if action.text() == "高级")
        sub = [action.text() for action in submenu.actions() if action.text()]
        assert sub == ["会话与诊断", "管理长期记忆", "Live2D Demo"], sub
        for label in ("会话与诊断", "管理长期记忆", "Live2D Demo"):
            assert label not in top, f"{label} 不该留在顶层菜单"
    finally:
        tray.tray.hide()


def test_pet_window_reports_visibility_changes(qapp, pet_window):
    """桌宠显示 / 隐藏要发信号，托盘菜单才知道该灰掉哪一个。"""
    seen = []
    pet_window.visibility_changed.connect(seen.append)
    pet_window.show()
    qapp.processEvents()
    pet_window.hide()
    qapp.processEvents()
    assert seen == [True, False], f"可见性信号没发对：{seen}"


def test_tray_visibility_actions_are_mutually_exclusive(qapp, pet_window):
    """桌宠可见时只给「隐藏」，不可见时只给「显示」。"""
    from app.core.qt.qt_compat import QObject
    from app.core.qt.tray import TrayController
    from app.ui.ui_controller import UIController

    controller = UIController.__new__(UIController)
    QObject.__init__(controller)
    tray = TrayController("测试托盘")
    controller.tray = tray
    controller.pet = pet_window
    try:
        pet_window.show()
        qapp.processEvents()
        controller._refresh_tray_visibility()
        assert not tray.act_show.isEnabled(), "桌宠显示时「显示桌宠」不该可点"
        assert tray.act_hide.isEnabled(), "桌宠显示时「隐藏桌宠」该可点"

        pet_window.hide()
        qapp.processEvents()
        controller._refresh_tray_visibility()
        assert tray.act_show.isEnabled(), "桌宠隐藏时「显示桌宠」该可点"
        assert not tray.act_hide.isEnabled(), "桌宠隐藏时「隐藏桌宠」不该可点"
    finally:
        tray.tray.hide()


def test_task14_pet_panel_and_history_use_token_names():
    """桌宠面板与会话历史窗的皮肤走令牌名。"""
    panel = (ROOT / "app/ui/pet_panel.py").read_text("utf-8")
    for token in ("@sub", "@accent", "@accent-bg", "@accent-lt", "@text"):
        assert token in panel, f"桌宠面板皮肤里没有 {token}"
    history = (ROOT / "app/ui/chat_window/history_dialog.py").read_text("utf-8")
    assert "background:@card" in history.replace(" ", ""), \
        "会话历史窗的对话框底色要写令牌名"


def test_sprite_window_can_resume_before_and_after_hiding(qapp, tmp_path):
    sprites = tmp_path / "sprites"
    sprites.mkdir()
    fallback = tmp_path / "fallback.png"
    pixmap = QPixmap(64, 64)
    pixmap.fill(Qt.GlobalColor.red)
    assert pixmap.save(str(fallback))
    pet = PetWindow()
    try:
        pet._suspend_timers()
        pet._resume_timers()
        pet.show()
        qapp.processEvents()
        assert pet.isVisible()
        pet.hide()
        qapp.processEvents()
        assert pet.lifecycle == "recovery"
        pet.show()
        qapp.processEvents()
        assert pet.isVisible()
    finally:
        pet.close()
        if pet.renderer: pet.renderer.shutdown()
        pet.deleteLater()
        qapp.processEvents()




def test_live2d_renderer_exposes_webengine_hook():
    from app.infra.rendering.live2d_renderer import Live2DRenderer

    assert hasattr(Live2DRenderer, "set_webengine_hook"), "渲染器没有『WebEngine 就绪』回调入口"
    src = inspect.getsource(Live2DRenderer._build_webengine)
    assert "_webengine_hook" in src, "_build_webengine 没有调用就绪回调 —— 后来的 view 收不到拖动"


def test_petwindow_registers_the_hook():
    from app.ui.pet_window import PetWindow

    src = inspect.getsource(PetWindow._mount_display)
    assert "set_webengine_hook" in src, (
        "PetWindow 没注册 WebEngine 就绪回调：延迟建出来的 Live2D view 上不会装事件过滤器，"
        "表现就是「拖不动、右键没反应」")




def test_reply_pages_priority_and_replacement(pet_window):
    pet = pet_window
    reply = "请先检查。"*40 + "现在好了。"
    pet.show_streaming_bubble(reply)
    assert "现在好了" in pet._bubble_text
    pet.show_bubble("我饿了")
    assert "现在好了" in pet._bubble_text
    pet._bubble_label.browse(-1)
    assert "现在好了" not in pet._bubble_text
    pet._bubble_label.browse(1)
    assert "现在好了" in pet._bubble_text
    pet.show_streaming_bubble("重写后的 Qt Widgets")
    pet.stop_streaming_bubble()
    assert pet._bubble_text == "重写后的 Qt Widgets"
    pet._bubble_until = 0
    pet._bubble_label.pinned = True
    pet._check_bubble_timeout()
    assert pet._bubble_text
    pet._bubble_label.pinned = False
    pet._check_bubble_timeout()
    assert not pet._bubble_text


def test_bubble_hides_code_and_attachments(pet_window):
    pet_window.show_streaming_bubble("例子\n```py\nsecret()\n```\n![图](file:///test.png)")
    shown = pet_window._bubble_text
    assert "secret" not in shown and "file:" not in shown
    assert "代码" in shown and "图片" in shown


def test_private_mode_hides_body_and_stream(pet_window):
    pet_window.private_mode = True
    pet_window.begin_reply()
    pet_window.show_streaming_bubble("私密信息")
    pet_window.show_bubble("提醒正文")
    assert not pet_window._bubble_text
    assert not pet_window._bubble_timer.isActive()


def test_quick_input_only_keeps_draft_and_cancels_hold(pet_window, qapp):
    from PyQt5.QtTest import QTest
    pet = pet_window
    pet.show()
    pet.toggle_chat_input(True)
    controls = pet._controls
    assert controls.top.isVisible() and controls.bottom.isHidden()
    pet._chat_input.setText("保留这句")
    signals = []
    pet.mic_pressed.connect(lambda: signals.append("press"))
    pet.mic_released.connect(lambda: signals.append("release"))
    pet.stop_requested.connect(lambda: signals.append("stop"))
    QTest.mouseClick(controls.mic, Qt.MouseButton.LeftButton)
    QTest.mousePress(controls.mic, Qt.MouseButton.LeftButton)
    QTest.keyClick(pet._chat_input, Qt.Key.Key_Escape)
    QTest.mouseRelease(controls.mic, Qt.MouseButton.LeftButton)
    assert signals == ["press", "release", "press", "stop"]
    assert not controls.visible
    assert pet._chat_input.text() == "保留这句"


def test_action_mask_extends_for_props_and_resets_on_stop(pet_window):
    from app.core.qt.qt_compat import QPoint, QRegion
    pet = pet_window
    original = QRegion(144, 56, 112, 305)
    pet._body_region = original
    pet.set_action_mask("moving")
    assert pet.mask().contains(QPoint(80, 114))
    assert not pet.mask().contains(QPoint(10, 14))
    assert pet._body_region == original
    pet.set_action_mask("sleeping")
    assert not pet.mask().contains(QPoint(80, 114))
    assert pet.mask().contains(QPoint(134, 114))
    pet._apply_display_size_now(.8)
    assert pet.mask().contains(QPoint(268, 228))
    pet.set_action_mask("")
    assert not pet.mask().contains(QPoint(268, 228))
    assert pet.mask().contains(QPoint(390, 300))


def test_right_click_bars_survive_transparent_gap_and_toggle(pet_window, qapp):
    from PyQt5.QtTest import QTest
    from app.core.qt.qt_compat import QEvent, QRegion, QToolButton
    pet = pet_window
    pet.show()
    pet._body_region = QRegion(144, 56, 112, 305)
    pet._apply_overlay_mask()
    pet.mouse_entered.emit()
    assert pet._controls is None
    QTest.mouseClick(pet._display_widget, Qt.MouseButton.RightButton)
    qapp.processEvents()
    controls = pet._controls
    assert not getattr(pet, "_companion_panel", None)
    assert controls.top.isVisible() and controls.bottom.isVisible()
    assert [b.text() for b in controls.bottom.findChildren(QToolButton)] == [
        "投喂", "面板", "互动", "自定", "系统"]
    qapp.sendEvent(pet._display_widget, QEvent(QEvent.Type.Leave))
    qapp.sendEvent(pet, QEvent(QEvent.Type.Leave))
    qapp.processEvents()
    assert controls.top.isVisible() and controls.bottom.isVisible()
    assert pet.mask() == pet._body_region
    sent = []
    pet.chat_input_sent.connect(sent.append)
    pet._chat_input.setText("  试一下  ")
    QTest.mouseClick(controls.send, Qt.MouseButton.LeftButton)
    assert sent == ["试一下"]
    QTest.mouseClick(pet, Qt.MouseButton.RightButton)
    assert not controls.visible
    QTest.mouseClick(pet, Qt.MouseButton.RightButton)
    assert pet._chat_input.text() == "  试一下  "
    QTest.keyClick(pet._chat_input, Qt.Key.Key_Return)
    assert sent == ["试一下", "试一下"]
    QTest.keyClick(pet._chat_input, Qt.Key.Key_Escape)
    assert not controls.visible


def _control_button(bar, text):
    from app.core.qt.qt_compat import QToolButton
    return next(button for button in bar.findChildren(QToolButton) if button.text() == text)


def test_right_click_menus_are_lazy_and_route_existing_actions(pet_window, qapp):
    from types import SimpleNamespace
    from PyQt5.QtTest import QTest
    from tests.support.widgets import PanelPet
    pet = pet_window
    pet.show()
    pet.renderer = PanelPet().renderer
    food = SimpleNamespace(name="苹果", price=2.5, desc="")
    pet.food_store = SimpleNamespace(items=[food], grouped=lambda: [("水果", [food])])
    pet.checkin_status_fn = lambda: True
    calls = []
    pet._on_feed_picked = calls.append
    pet.appearance_selected = lambda group, key: calls.append((group, key))
    pet.game_requested.connect(calls.append)
    pet.inbox_requested.connect(lambda: calls.append("inbox"))
    pet.open_settings_requested.connect(lambda: calls.append("settings"))
    pet.chat_requested.connect(lambda: calls.append("chat"))
    pet.stop_requested.connect(lambda: calls.append("stop"))

    def open_menu(title):
        QTest.mouseClick(pet, Qt.MouseButton.RightButton)
        controls = pet._controls
        QTest.mouseClick(_control_button(controls.bottom, title), Qt.MouseButton.LeftButton)
        qapp.processEvents()
        assert controls.menu.isVisible() and controls.visible
        return {a.text(): a for a in controls.menu.actions()}

    open_menu("投喂")["苹果 · 2.5 金币"].trigger()
    assert not pet._controls.visible
    actions = open_menu("互动")
    assert not actions["今日已签到"].isEnabled()
    menu = pet._controls.menu
    QTest.mouseClick(menu, Qt.MouseButton.LeftButton, pos=menu.actionGeometry(actions["五子棋"]).center())
    open_menu("自定")["配件"].menu().actions()[0].trigger()
    open_menu("系统")["提醒与消息"].trigger()
    open_menu("系统")["打开控制台"].trigger()
    pet._toggle_controls()
    _control_button(pet._controls.top, "停止").click()
    _control_button(pet._controls.top, "聊天记录").click()
    assert calls == [food, "gomoku", ("dress", "hat"), "inbox", "settings", "stop", "chat"]
    assert not getattr(pet, "_companion_panel", None)
    pet._toggle_controls()
    _control_button(pet._controls.bottom, "面板").click()
    assert pet._status_bar.isVisible() and not pet._controls.bottom.isVisible()
    assert getattr(pet, "_companion_panel", None) is None
    pet._controls.hide()


def test_controls_close_on_outside_click_and_protect_private_draft(pet_window, qapp):
    from PyQt5.QtTest import QTest
    from app.core.qt.qt_compat import QEvent, QWidget
    pet = pet_window
    pet.show()
    pet._toggle_controls()
    controls = pet._controls
    controls.input.setText("不显示在会议中")
    outside = QWidget()
    outside.show()
    try:
        QTest.mouseClick(outside, Qt.MouseButton.LeftButton)
        assert not controls.visible
        pet.private_mode = True
        pet._toggle_controls()
        assert controls.bottom.isVisible() and not controls.top.isVisible()
        assert not controls.input.isVisible()
        _control_button(controls.bottom, "系统").click()
        assert controls.menu.isVisible()
        pet.hide()
        assert not controls.visible and controls.menu is None
        pet.private_mode = False
        pet.show()
        assert not controls.visible
        pet._toggle_controls()
        assert controls.input.text() == "不显示在会议中"
        qapp.sendEvent(qapp, QEvent(QEvent.Type.ApplicationDeactivate))
        assert not controls.visible
    finally:
        outside.close()


def test_controls_clear_model_track_position_and_fit_screen(pet_window, qapp):
    from app.core.qt.qt_compat import QPoint, QRegion, QRect
    pet = pet_window
    bounds = qapp.primaryScreen().availableGeometry()
    pet.move(bounds.center() - pet.rect().center())
    pet.show()
    pet._body_region = QRegion(140, 48, 120, 306)
    pet._toggle_controls()
    controls = pet._controls
    model = pet._body_region.boundingRect().translated(pet.pos())
    assert controls.top.geometry().bottom() < model.top()
    assert controls.bottom.geometry().top() > model.bottom()
    previous = controls.top.pos()
    pet.move(pet.pos() + QPoint(10, 0))
    assert controls.top.pos() == previous + QPoint(10, 0)
    pet._apply_display_size_now(.2)
    pet._body_region = QRegion(70, 25, 60, 160)
    pet.show_streaming_bubble("这是一段正在生成的回复。" * 12)
    for corner in (bounds.topLeft(), bounds.topRight(), bounds.bottomLeft(), bounds.bottomRight()):
        pet.move(min(corner.x(), bounds.right() - pet.width() + 1),
                 min(corner.y(), bounds.bottom() - pet.height() + 1))
        qapp.processEvents()
        bubble = QRect(pet._bubble_label.geometry()).translated(pet.pos())
        for bar in (controls.top, controls.bottom):
            assert bar.isVisible() and bounds.contains(bar.geometry())
            assert not bar.geometry().intersects(bubble)
            assert not bar.geometry().intersects(pet._body_region.boundingRect().translated(pet.pos()))
        assert controls.top.rect().contains(QRect(controls.mic.mapTo(controls.top, QPoint()), controls.mic.size()))
        assert controls.top.rect().contains(QRect(controls.input.mapTo(controls.top, QPoint()), controls.input.size()))
    pet.toggle_chat_input(False)
    assert pet._bubble_label.y() == 10


def test_mood_stays_in_panel_and_out_of_composer(pet_window, qapp):
    from app.core.qt.qt_compat import QLabel, QProgressBar, QToolButton
    from app.modules.pet.state import PetState
    pet = pet_window
    state = PetState(feeling=73)
    pet.attach_state(state)
    pet.companion_snapshot_fn = lambda: {"pet": {"feeling": state.feeling}}
    pet.show()
    pet._toggle_controls()
    top = pet._controls.top
    assert not top.findChildren(QProgressBar)
    assert not any("心情" in label.text() for label in top.findChildren(QLabel))
    assert {b.text() for b in top.findChildren(QToolButton)} == {"发送", "按住说话", "停止", "聊天记录"}
    _control_button(pet._controls.bottom, "面板").click()
    from app.core.qt.qt_compat import QTabWidget, QPushButton
    panel = pet._status_bar
    assert panel.isVisible() and not top.isVisible()
    assert not panel.findChildren(QTabWidget) and not panel.findChildren(QPushButton)
    assert len(panel.findChildren(QProgressBar)) == 4
    assert pet._status_values["feeling"].text() == "73"
    state.level, state.feeling = 12, 30
    state.on_change()
    assert "Lv.12" in pet._status_level.text()
    assert pet._status_bars["feeling"].value() == 30
    assert panel.screen().availableGeometry().contains(panel.frameGeometry())
    pet._controls.hide()
    assert not panel.isVisible()


def test_bars_resize_with_pet_and_keep_draft(pet_window, qapp):
    from app.core.qt.qt_compat import QFrame, QPoint, QRect, QToolButton
    pet = pet_window
    pet.show()
    pet._toggle_controls()
    controls = pet._controls
    controls.input.setText("保留输入")
    bounds = qapp.primaryScreen().availableGeometry()
    sizes = {}
    for scale in (.4, 1., .8, .6, .2, .4):
        pet._apply_display_size_now(scale)
        pet.move(bounds.center() - pet.rect().center())
        qapp.processEvents()
        top, bottom = controls.top, controls.bottom
        assert top.width() == bottom.width() <= pet.width()
        for bar in (top, bottom):
            assert bar.isVisible() and bounds.contains(bar.geometry())
            assert bar.findChild(QFrame, "petBar").geometry() == bar.rect()
            rects = []
            widgets = bar.findChildren(QToolButton)
            if bar is top:
                widgets.append(controls.input)
            for widget in widgets:
                rect = QRect(widget.mapTo(bar, QPoint()), widget.size())
                assert bar.rect().contains(rect)
                assert all(not rect.intersects(other) for other in rects)
                assert widget.width() >= widget.fontMetrics().horizontalAdvance(widget.text())
                rects.append(rect)
        assert controls.input.text() == "保留输入"
        sizes[scale] = (top.width(), top.height(), bottom.height(), controls.input.width(),
                        controls.send.width(), controls.mic.width(), _control_button(bottom, "面板").width())
    for column in zip(*(sizes[s] for s in sorted(sizes)), strict=True):
        assert list(column) == sorted(set(column))
    pet.toggle_chat_input(False)
    pet._apply_display_size_now(.2)
    pet.toggle_chat_input(True)
    qapp.processEvents()
    assert controls.top.width() == sizes[.2][0] and controls.bottom.isHidden()
    assert controls.input.text() == "保留输入"
