"""界面反馈的回归：真实 Qt 点击、头像接口与邮件正文。"""
import io
import logging
from email.message import EmailMessage
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from app.modules.appearance.service import save_avatar, resolve_avatar
from app.modules.mail.content import parse_message, safe_mail_html


def picture(format="JPEG"):
    output = io.BytesIO()
    Image.new("RGB", (400, 240), "#7799cc").save(output, format)
    return output.getvalue()


def test_avatar_upload_normalizes_and_selects_same_image(tmp_path):
    from app.modules.appearance.router import register_avatar_routes
    selected = []
    app = FastAPI()
    control = SimpleNamespace(action=lambda action, **kw: selected.append((action, kw)) or {"ok": True})
    register_avatar_routes(app, tmp_path, lambda: control)
    with TestClient(app) as client:
        response = client.post("/api/avatar", content=picture())
        assert response.status_code == 200
        target = Path(response.json()["path"])
        assert selected == [("set_avatar", {"path": str(target)})]
        assert resolve_avatar(tmp_path, str(target)) == target
        with Image.open(target) as image:
            assert image.format == "PNG" and image.size == (256, 256)
        preview = client.get("/api/avatar", params={"path": str(target), "v": "new"})
        assert preview.status_code == 200 and preview.content == target.read_bytes()
        assert preview.headers["cache-control"] == "no-cache"
        assert client.get("/api/avatar", params={"path": str(tmp_path / "other.png")}).status_code == 400
        assert client.post("/api/avatar", content=b"invalid image").status_code == 400
        assert client.post("/api/avatar", content=b"x" * (5*1024*1024+1)).status_code == 413


def test_avatar_disconnected_does_not_report_selection_success(tmp_path):
    from app.modules.appearance.router import register_avatar_routes
    app = FastAPI()
    register_avatar_routes(app, tmp_path, lambda: SimpleNamespace(action=lambda *a, **kw: {"ok": False}))
    with TestClient(app) as client:
        assert client.post("/api/avatar", content=picture()).status_code == 409


def test_mail_keeps_layout_and_literal_entities_without_active_content():
    message = EmailMessage()
    message["Subject"] = "中文排版"
    message.set_content('''<html><head><style>body{display:none}</style></head><body>
        <table><tr><td style="color:#aa0000;padding:12px" onclick="bad()">你好 &amp;lt;世界&amp;gt;</td></tr></table>
        <script>bad()</script><img src="https://tracker.invalid/pixel" alt="插图"><iframe src="https://bad.invalid"></iframe>
        </body></html>''', subtype="html")
    result = parse_message(message.as_bytes())
    assert "&lt;世界&gt;" in result["body"]
    assert "<table>" in result["body_html"] and "color:#aa0000" in result["body_html"]
    assert "&amp;lt;世界&amp;gt;" in result["body_html"]
    assert not any(s in result["body_html"] for s in ("onclick", "bad()", "<script", "<iframe"))
    # 外部图片只保留惰性地址，点击加载前不能出现可联网的 src。
    assert 'data-remote-src="https://tracker.invalid' in result["body_html"]
    assert ' src="https://tracker.invalid' not in result["body_html"]


def test_mail_gb2312_declared_extended_chinese():
    raw = b'Content-Type: text/plain; charset=gb2312\r\n\r\n' + "中文𠮷".encode("gb18030")
    assert parse_message(raw)["body"] == "中文𠮷"


def test_mail_related_images_render_from_mime_without_external_requests():
    message = EmailMessage()
    message.set_content('<p>图片正文</p><img src="cid:local-photo" alt="照片">', subtype="html")
    message.add_related(picture("PNG"), maintype="image", subtype="png", cid="<local-photo>")
    html = parse_message(message.as_bytes())["body_html"]
    assert '<img src="data:image/png;base64,' in html or 'src="data:image/png;base64,' in html
    assert "cid:local-photo" not in html


def test_log_configuration_is_repeatable_and_preserves_exceptions(tmp_path):
    from app.core.logging import configure_logging, ConsoleFormatter
    root = logging.getLogger()
    previous = list(root.handlers), root.level
    try:
        configure_logging(tmp_path, "test-service")
        configure_logging(tmp_path, "test-service")
        assert len([h for h in root.handlers if getattr(h, "_desktop_pet", False)]) == 2
        try:
            raise ValueError("可定位的异常")
        except ValueError:
            logging.getLogger("test.ui").exception("处理失败")
        output = (tmp_path / "logs/test-service.log").read_text("utf-8")
        assert "ERROR" in output and "test-service" in output and "ValueError" in output
        assert "\x1b[" not in output
        record = logging.LogRecord("test.ui", logging.INFO, "", 1, "正常", (), None)
        assert "正常" in ConsoleFormatter("pet").format(record)
    finally:
        for handler in list(root.handlers):
            if getattr(handler, "_desktop_pet", False):
                root.removeHandler(handler)
                handler.close()
        root.handlers[:] = previous[0]
        root.setLevel(previous[1])


@pytest.fixture
def chat(qapp, tmp_path, monkeypatch):
    from app.core.configuration.config import CharacterConfig, LLMConfig
    from app.core.qt.qt_compat import QSettings
    from app.ui.chat_window import ChatWindow, Message
    monkeypatch.chdir(tmp_path)
    QSettings.setDefaultFormat(QSettings.IniFormat)
    QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, str(tmp_path / "qt-settings"))
    window = ChatWindow(LLMConfig(), CharacterConfig(name="测试"), 
                        asr_enabled=False, cfg_path=str(tmp_path / "config.yaml"))
    window.resize(650, 600)
    window.show()
    window._show_tool_steps = True
    window.history = [Message(role="assistant", content=f"第 {i} 条消息\n"+"正文\n"*3,
                              tools=[("calculate", '{"expression":"1+1"}', "2")]) for i in range(30)]
    window._rebuild_chat_view_from_history()
    for _ in range(3):
        qapp.processEvents()
    yield window
    window.close()
    window.deleteLater()
    qapp.processEvents()


def test_tools_rebuild_keeps_reading_position_and_latest_button_works(chat, qapp):
    from app.core.qt.qt_compat import QUrl
    bar = chat.chat_view.verticalScrollBar()
    bar.setValue(bar.maximum() // 2)
    before = bar.value()
    for _ in range(2):
        chat._on_chat_anchor_clicked(QUrl(f"#tools-{id(chat.history[10])}"))
        for _ in range(3):
            qapp.processEvents()
        assert abs(bar.value()-before) < 5
    button = chat._latest_messages.button
    assert button.isVisibleTo(chat)
    button.click()
    qapp.processEvents()
    assert bar.value() == bar.maximum() and not button.isVisibleTo(chat)


def test_actual_link_click_emits_once_and_never_navigates_to_top(chat, qapp):
    from PyQt5.QtTest import QTest
    from app.core.qt.qt_compat import Qt, QTextCursor
    view = chat.chat_view
    bar = view.verticalScrollBar()
    cursor = view.document().find("已执行操作", view.document().characterCount()//2)
    assert not cursor.isNull()
    # 把一条真实链接放到视口中部，使用鼠标事件而非直接调用槽函数。
    cursor.setPosition(cursor.selectionStart()+2)
    view.setTextCursor(cursor)
    view.ensureCursorVisible()
    qapp.processEvents()
    point = view.cursorRect(cursor).center()
    assert view.anchorAt(point).startswith("#tools-")
    seen = []
    view.anchorClicked.connect(lambda url: seen.append(url.toString()))
    before = bar.value()
    assert before > 0
    QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=point)
    for _ in range(3):
        qapp.processEvents()
    assert len(seen) == 1
    assert abs(bar.value()-before) < 5
    assert "第 29 条消息" in view.toPlainText()


def test_collapsing_tools_at_bottom_stays_at_latest(chat, qapp):
    from app.core.qt.qt_compat import QUrl
    bar = chat.chat_view.verticalScrollBar()
    for _ in range(2):
        bar.setValue(bar.maximum())
        chat._on_chat_anchor_clicked(QUrl(f"#tools-{id(chat.history[-1])}"))
        for _ in range(3):
            qapp.processEvents()
        assert bar.value() == bar.maximum()


def test_popup_closes_on_outside_click(qapp):
    from PyQt5.QtTest import QTest
    from app.core.qt.qt_compat import Qt, QWidget, QPoint
    from app.ui.pet_panel import PetPanel
    from tests.support.widgets import PanelPet
    pet, outside = PanelPet(), QWidget()
    outside.resize(300, 300)
    outside.show()
    panel = PetPanel(pet)
    try:
        panel.open_near(QPoint(340, 340))
        qapp.processEvents()

        assert panel.isVisible()
        QTest.mouseClick(outside, Qt.MouseButton.LeftButton, pos=QPoint(10, 10))
        qapp.processEvents()
        assert not panel.isVisible()
        assert not panel._timer.isActive()
    finally:
        panel.close()
        outside.close()
        pet.close()
        panel.deleteLater()
        outside.deleteLater()
        pet.deleteLater()
        qapp.processEvents()


def test_proactive_message_enters_context_and_survives_stream_refresh(chat):
    from app.ui.chat_window import Message
    chat.history.clear()
    chat.chat_view.clear()
    chat._current_bot_msg = Message(role="assistant", content="正常回复")
    chat._streaming_anchor_pos = chat._insert_placeholder(chat._current_bot_msg)
    chat.append_proactive("记得喝水，今天过得怎么样？")
    chat._refresh_streaming_message(finished=True)
    assert "记得喝水" in chat.chat_view.toPlainText()
    assert "正常回复" in chat.chat_view.toPlainText()
    assert chat._model_message(chat.history[-1]).content == "记得喝水，今天过得怎么样？"
    assert sum(m.content == "记得喝水，今天过得怎么样？" for m in chat.chat_store.all()) == 1


def test_new_display_delegate_receives_right_click_filter(qapp):
    from PyQt5.QtCore import QChildEvent
    from PyQt5.QtTest import QTest
    from app.core.qt.qt_compat import QObject, QEvent, Qt, QWidget
    from app.ui.pet_window import PetWindow

    class Receiver(QObject):
        def __init__(self):
            super().__init__()
            self.presses = 0

        def _is_display_widget(self, obj):
            return True

        def eventFilter(self, obj, event):
            if event.type() == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.RightButton:
                self.presses += 1
            return False

    receiver = Receiver()
    display, delegate = QWidget(), QWidget()
    try:
        PetWindow._filter_display_event(receiver, display, QChildEvent(QEvent.Type.ChildAdded, delegate))
        QTest.mouseClick(delegate, Qt.MouseButton.RightButton)
        assert receiver.presses == 1
    finally:
        display.deleteLater()
        delegate.deleteLater()
