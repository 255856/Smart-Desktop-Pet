
from tests.support.widgets import PanelPet

import pytest

from app.core.qt.qt_compat import QApplication, QPushButton, QSettings, QWidget


@pytest.fixture
def qapp():
    return QApplication.instance() or QApplication([])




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
        assert [panel.tabs.tabText(i) for i in range(panel.tabs.count())] == ["陪伴", "装扮", "消息"]
        find_button(panel, "聊一会儿").click()
        assert chat == [True]
        panel.open_near(screen.bottomRight())
        find_button(panel, "每日签到 · +100 金币").click()
        qapp.processEvents()
        assert not find_button(panel, "今日已签到").isEnabled()
        panel.tabs.setCurrentIndex(1)
        find_button(panel, "开心").click()
        find_button(panel, "帽子").click()
        qapp.processEvents()
        assert pet.events == [("emotion", "happy")]
        assert find_button(panel, "帽子").isChecked()
        panel.tabs.setCurrentIndex(0)
        find_button(panel, "五子棋").click()
        assert games == ["gomoku"]
        panel.open_near(screen.bottomRight())
        panel.tabs.setCurrentIndex(2)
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


def test_panel_reads_messages_only_when_shown_and_keeps_unknown_values(qapp):
    from app.ui.pet_panel import PetPanel
    pet = PanelPet()
    point = qapp.primaryScreen().availableGeometry().center()
    calls = []
    pet.companion_snapshot_fn = lambda: {"pet": {"money": 10.5, "feeling": 89.2, "strength": 0}}
    pet.notification_summary_fn = lambda: calls.append(1) or {"counts": {"unread": 1}}
    panel = PetPanel(pet)
    try:
        panel.open_near(point)
        assert not calls
        assert "10.5" in panel.balance.text()
        assert "心情 89" in panel.summary.text()
        assert "体力 0" in panel.summary.text()
        assert "饮水 —" in panel.summary.text()
        panel.tabs.setCurrentIndex(2)
        assert len(calls) == 1
        inbox = find_button(panel, "打开收件箱")
        panel._timer.timeout.emit()
        assert len(calls) == 2
        assert inbox is find_button(panel, "打开收件箱")
        panel.hide()
        panel.tabs.setCurrentIndex(0)
        panel.tabs.setCurrentIndex(2)
        assert len(calls) == 2
        panel.open_near(point)
        assert len(calls) == 3
        panel.tabs.setCurrentIndex(1)
        panel._timer.timeout.emit()
        assert len(calls) == 3
    finally:
        panel.close()
        pet.close()
        panel.deleteLater()
        pet.deleteLater()
        qapp.processEvents()


def test_panel_reopens_without_replacing_buttons_or_changing_size(qapp):
    from PyQt5.QtTest import QTest
    from app.core.qt.qt_compat import Qt
    from app.ui.pet_panel import PetPanel
    pet = PanelPet()
    panel = PetPanel(pet)
    point = qapp.primaryScreen().availableGeometry().bottomRight()
    try:
        panel.open_near(point)
        qapp.processEvents()
        size = panel.size()
        hat = find_button(panel, "帽子")
        for _ in range(8):
            panel.hide()
            panel.open_near(point)
            panel.tabs.setCurrentIndex(1)
            qapp.processEvents()
            QTest.mouseClick(hat, Qt.MouseButton.LeftButton)
            assert hat is find_button(panel, "帽子")
            assert panel.size() == size
            assert hat.isChecked()
    finally:
        panel.close()
        pet.close()
        panel.deleteLater()
        pet.deleteLater()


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
                       asr_enabled=False, cfg_path=str(tmp_path / "config.yaml"))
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
