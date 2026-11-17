from types import SimpleNamespace

import pytest

from app.core.qt.qt_compat import QApplication, QPoint, QPushButton, QSettings, Qt, Signal, QWidget


@pytest.fixture
def qapp():
    return QApplication.instance() or QApplication([])


class PanelPet(QWidget):
    chat_requested = Signal()
    open_settings_requested = Signal()
    inbox_requested = Signal()
    checkin_requested = Signal()
    game_requested = Signal(str)

    def __init__(self):
        super().__init__()
        self.events = []
        self.checked = False
        self.active = set()
        self.animator = SimpleNamespace(
            set_emotion=lambda name: self.events.append(("emotion", name)),
            set_hairstyle=lambda name: self.events.append(("hair", name)),
            play_animation=lambda name: self.events.append(("play", name)),
            play_custom_action=lambda key: self.events.append(("custom", key)),
        )
        self.renderer = SimpleNamespace(
            get_renderer_type=lambda: "live2d",
            get_emotion_options=lambda: [("happy", "开心")],
            supports_hairstyles=lambda: True,
            get_hairstyle_options=lambda: [("short", "短发")],
            get_menu_groups=lambda: [{"id": "dress", "label": "配件", "items": [("hat", "帽子")]}],
            activate_menu_item=lambda group, key: self.active.add(key),
            get_active_items=lambda: self.active,
            get_play_options=lambda: [("wave", "挥手")],
            get_custom_actions=lambda: [{"id": "custom", "name": "比心"}],
        )
        self.companion_snapshot_fn = lambda: {"pet": {"level": 3, "money": 150, "feeling": 80, "strength_food": 65}}
        self.notification_summary_fn = lambda: {"items": [{"title": "一条真实通知"}], "counts": {"unread": 1}}
        self.checkin_status_fn = lambda: self.checked
        self.checkin_requested.connect(lambda: setattr(self, "checked", True))

    def _pet_name(self):
        return "测试桌宠"


def find_button(widget, label):
    return next(button for button in widget.findChildren(QPushButton) if button.text() == label)


def test_pet_panel_routes_model_actions_and_stays_on_screen(qapp):
    from app.ui.pet_panel import PetPanel
    pet = PanelPet()
    panel = PetPanel(pet)
    chat, inbox, games = [], [], []
    pet.chat_requested.connect(lambda: chat.append(True))
    pet.inbox_requested.connect(lambda: inbox.append(True))
    pet.game_requested.connect(games.append)
    screen = qapp.primaryScreen().availableGeometry()
    try:
        panel.open_near(screen.bottomRight())
        qapp.processEvents()
        assert screen.contains(panel.frameGeometry())
        assert [panel.tabs.tabText(i) for i in range(4)] == ["陪伴", "装扮", "动作", "消息"]
        find_button(panel, "聊一会儿").click()
        assert chat == [True]
        find_button(panel, "每日签到 · +100 金币").click()
        qapp.processEvents()
        assert not find_button(panel, "今日已签到").isEnabled()
        panel.tabs.setCurrentIndex(1)
        find_button(panel, "开心").click()
        find_button(panel, "短发").click()
        find_button(panel, "帽子").click()
        qapp.processEvents()
        assert pet.events[:2] == [("emotion", "happy"), ("hair", "short")]
        assert find_button(panel, "帽子").isChecked()
        panel.tabs.setCurrentIndex(2)
        find_button(panel, "挥手").click()
        find_button(panel, "五子棋").click()
        assert pet.events[-1] == ("play", "wave") and games == ["gomoku"]
        panel.tabs.setCurrentIndex(3)
        find_button(panel, "打开收件箱").click()
        assert inbox == [True]
        panel.hide()
        assert not panel._timer.isActive()
    finally:
        panel.close()
        pet.close()
        panel.deleteLater()
        pet.deleteLater()
        qapp.processEvents()


def test_pet_panel_foods_are_direct_actions_with_category_and_price(qapp):
    from app.core.qt.qt_compat import QComboBox
    from app.modules.pet.works import Item, ItemStore
    from app.ui.pet_panel import PetPanel
    pet = PanelPet()
    food = Item(name="测试点心", type="Snack", price=10)
    drink = Item(name="测试饮水", type="Drink", price=0)
    pet.food_store = ItemStore(items=[food, drink])
    picked = []
    pet._on_feed_picked = picked.append
    panel = PetPanel(pet)
    try:
        panel.open_near(qapp.primaryScreen().availableGeometry().center())
        qapp.processEvents()
        categories = panel.findChild(QComboBox)
        categories.setCurrentIndex(1)
        qapp.processEvents()
        find_button(panel, "测试点心 · 10 金币").click()
        assert picked == [food]
        categories.setCurrentIndex(0)
        qapp.processEvents()
        find_button(panel, "测试饮水 · 免费").click()
        assert picked == [food, drink]
    finally:
        panel.close()
        pet.close()
        panel.deleteLater()
        pet.deleteLater()
        qapp.processEvents()


def test_theme_switch_updates_existing_and_new_widgets_without_losing_source(qapp):
    from app.core.qt.ui_theme import DARK, LIGHT
    from app.ui.theme_manager import install_theme
    widget = QWidget()
    widget.setStyleSheet(f'QWidget{{background:{LIGHT["card"]};color:{LIGHT["text"]};}}')
    try:
        manager = install_theme("dark")
        assert DARK["card"] in widget.styleSheet()
        child = QWidget(widget)
        child.setStyleSheet(f'background:{LIGHT["bg"]};')
        child.show()
        widget.show()
        qapp.processEvents()
        assert DARK["bg"] in child.styleSheet()
        manager.set_mode("light")
        assert LIGHT["card"] in widget.styleSheet()
        assert LIGHT["bg"] in child.styleSheet()
        manager.set_mode("dark")
        manager.set_mode("light")
        assert LIGHT["card"] in widget.styleSheet()
    finally:
        install_theme("light")
        widget.close()
        widget.deleteLater()
        qapp.processEvents()


def test_chat_narrow_layout_primary_action_and_searchable_history(qapp, tmp_path, monkeypatch):
    from app.core.configuration.config import CharacterConfig, LLMConfig
    from app.ui.chat_window import ChatWindow
    monkeypatch.chdir(tmp_path)
    QSettings.setDefaultFormat(QSettings.IniFormat)
    QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, str(tmp_path / "qt-settings"))
    chat = ChatWindow(LLMConfig(), CharacterConfig(name="较长的角色名称用于测试布局"),
                      str(tmp_path / "sprites"), asr_enabled=False, cfg_path=str(tmp_path / "config.yaml"))
    try:
        chat.resize(520, 420)
        chat.show()
        qapp.processEvents()

        assert chat.input_edit.width() > 250
        assert chat.btn_more.geometry().right() < chat.width()
        chat.input_edit.setPlainText("尚未发送的草稿")
        chat._set_composer_busy(True)
        assert chat.stop_btn.isVisibleTo(chat) and not chat.send_btn.isVisibleTo(chat)
        chat._set_composer_busy(False)
        assert chat.send_btn.isVisibleTo(chat) and not chat.stop_btn.isVisibleTo(chat)
        assert chat.input_edit.toPlainText() == "尚未发送的草稿"
        chat._details_action.setChecked(True)
        assert chat._details_frame.isVisibleTo(chat)
        chat.chat_store.add("user", "想去散步 <script>alert(1)</script>")
        chat.chat_store.add("assistant", "一起出门吧")
        chat._show_conversation_history()
        history = chat._history_dialog
        history.search.setText("散步")
        assert "散步" in history.content.toPlainText()
        assert "一起出门" not in history.content.toPlainText()
        assert "<script>" in history.content.toPlainText()
    finally:
        if getattr(chat, "_history_dialog", None):
            chat._history_dialog.close()
        chat.close()
        chat.deleteLater()
        qapp.processEvents()

def test_chat_theme_recolors_existing_text_without_changing_offsets(qapp):
    from app.core.qt.qt_compat import QTextBrowser, QTextCursor
    from app.core.qt.ui_theme import DARK, LIGHT
    from app.ui.theme_manager import install_theme
    install_theme("light")
    view = QTextBrowser()
    view.setObjectName("chat_view")
    view.setHtml(f'<p style="color:{LIGHT["text"]}">回复中的文字</p>'
                 f'<p style="background:{LIGHT["accent-bg"]}"><a href="#keep">保留链接</a></p>'
                 f'<table><tr><td style="background:{LIGHT["accent-bg"]}">消息气泡</td></tr></table>')
    view.show()
    qapp.processEvents()
    text, length = view.toPlainText(), view.document().characterCount()
    try:
        manager = install_theme("dark")
        cursor = QTextCursor(view.document())
        cursor.setPosition(1)
        assert cursor.charFormat().foreground().color().name().lower() == DARK["text"].lower()
        assert view.toPlainText() == text and view.document().characterCount() == length
        assert 'href="#keep"' in view.toHtml()
        table = view.document().rootFrame().childFrames()[0]
        assert table.cellAt(0, 0).format().background().color().name().lower() == DARK["accent-bg"].lower()
        manager.set_mode("light")
        cursor.setPosition(1)
        assert cursor.charFormat().foreground().color().name().lower() == LIGHT["text"].lower()
    finally:
        view.close()
        view.deleteLater()
        qapp.processEvents()
