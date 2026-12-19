"""只使用模拟应用与回执，不读取本机聊天或系统剪贴板。"""
from dataclasses import replace
import time

import pytest

from app.infra import desktop_message as msg
from app.infra.desktop_plan import Stop, Window, run_steps, validate

APP = Window(1, 23, "练习", "test.exe", 1)
DRAFT = dict(window="练习", action="draft", target="小明", text="第一行\n第二行", send=True)


class MockApp:
    def __init__(self):
        self.state = msg.Conversation("工作号", "chat-1", "小明", "联系人", attachments=(("文档", "id1"),))
        self.writes = []

    def read(self, window):
        return self.state

    def submit(self, window, expected, body):
        assert self.state == expected and window == APP
        self.writes.append(body)
        return msg.Receipt(expected.account, expected.conversation_id, "new", body, expected.attachments)


@pytest.fixture
def prepared(monkeypatch):
    app = MockApp()
    monkeypatch.setattr(msg, "adapter_for", lambda w: app)
    return msg.prepare_review(APP, DRAFT)


def send(review, app, *, cancel=False, same=True):
    return msg.deliver(review, app, msg.MessageChoice("send", "新正文"), lambda: cancel, lambda w: same)


def test_draft_is_separate_and_fails_closed():
    validate([DRAFT])
    review, adapter = msg.prepare_review(APP, DRAFT)
    assert not review.can_send and adapter is None and "未核实" in review.details()
    with pytest.raises(Stop):
        send(review, adapter)
    with pytest.raises(Stop):
        run_steps([DRAFT], {"练习": APP}, None)
    for invalid in ([DRAFT, DRAFT], [dict(DRAFT, text="")], [dict(DRAFT, text="密码")],
                    [dict(DRAFT, ocr=True)], [dict(window="练习", action="observe", send=True)]):
        with pytest.raises(Stop):
            validate(invalid)


@pytest.mark.parametrize("change", [
    {"account": "其他"}, {"conversation_id": "chat-2"}, {"recipient": "小红"},
    {"kind": "群聊"}, {"body": "手动修改"}, {"attachments": (("文档", "id2"),)}, {"attachments": ()}])
def test_review_changes_invalidate_before_submit(prepared, change):
    review, app = prepared
    assert review.can_send
    app.state = replace(app.state, **change)
    with pytest.raises(Stop, match="发生变化"):
        send(review, app)
    assert not app.writes


def test_cancel_expiry_mismatch_and_edit(prepared):
    review, app = prepared
    with pytest.raises(Stop):
        send(replace(review, expires=time.monotonic() - 1), app)
    for args in ({"cancel": True}, {"same": False}):
        with pytest.raises(Stop):
            send(review, app, **args)
    assert not msg.prepare_review(APP, dict(DRAFT, send=False))[0].can_send
    assert not msg.prepare_review(APP, dict(DRAFT, target="小红"))[0].can_send
    assert not app.writes
    assert send(review, app)[2] == "desktop_sent"
    assert app.writes == ["新正文"]


@pytest.mark.parametrize("receipt", [None, "exception", "other"])
def test_unknown_receipt_never_retries(prepared, receipt):
    review, app = prepared
    def submit(w, expected, body):
        app.writes.append(body)
        if receipt == "exception":
            raise TimeoutError
        if receipt:
            return msg.Receipt("工作号", "chat-2", "id", body)
    app.submit = submit
    assert send(review, app)[0] == "unknown"
    assert app.writes == ["新正文"]


def test_message_ui_shows_real_state_and_uses_plain_text(qapp, prepared):
    from app.ui.chat_window.confirm_dialog import MessageDialog, QPlainTextEdit
    review, _ = prepared
    box = MessageDialog(review)
    details = box.findChildren(QPlainTextEdit)[0].toPlainText()
    assert all(v in details for v in ("工作号", "小明", "chat-1", "文档", "id1"))
    assert box.editor.toPlainText() == DRAFT["text"]
    assert not box.send_btn.isDefault()
    box.editor.setPlainText("<b>修改后</b>")
    box.send_btn.click()
    assert box.choice == msg.MessageChoice("send", "<b>修改后</b>")
    box = MessageDialog(replace(review, state=None))
    assert not hasattr(box, "send_btn")
    box.reject()
    assert box.choice is None
