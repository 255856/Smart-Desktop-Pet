"""翻页只改变聊天文档，历史库与模型上下文保持独立。"""
import pytest

from app.core.configuration.config import CharacterConfig, LLMConfig
from app.modules.chat.chat_store import ChatStore, StoredMessage
from app.ui.chat_window import ChatWindow, Message


@pytest.fixture
def saved_chat(qapp, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    store = ChatStore(data_file=tmp_path / "chat.db", legacy_json=None)
    store._messages = [
        StoredMessage("assistant" if i % 2 else "user", f"对话{i:03d}🐈",
                      tools=[["web_search", "{}", "晴", "ok"]] if i == 13 else [])
        for i in range(70)
    ]
    monkeypatch.setattr("app.ui.chat_window.ChatStore", lambda **kwargs: store)
    win = ChatWindow(LLMConfig(api_key=""), CharacterConfig(name="小汐"), asr_enabled=False)
    win.show()
    qapp.processEvents()
    yield win
    win._current_bot_msg = None
    win.close()
    win.deleteLater()
    qapp.processEvents()


def test_recent_page_and_search_are_independent(saved_chat, qapp):
    w = saved_chat
    view = w.chat_view
    assert view.toPlainText().count("对话") == 30
    assert "对话040" in view.toPlainText() and "对话069" in view.toPlainText()
    assert len(w.history) == 70
    w._show_conversation_history()
    w._history_dialog.search.setText("对话001")
    assert "对话001" in w._history_dialog.content.toPlainText()
    w._history_dialog.hide()
    w._drop_oldest_history()
    assert len(w.history) == 50
    w._rebuild_chat_view_from_history()
    qapp.processEvents()
    assert view.toPlainText().count("对话") == 30
    sb = view.verticalScrollBar()
    assert sb.value() == sb.maximum() > 0
    sb.setValue(0)
    qapp.processEvents()
    text = view.toPlainText()
    assert text.count("对话") == 60 and "已执行操作" in text
    assert abs(view.cursorRect(view.document().find("对话040")).top() -
               view.cursorRect(view.document().find("对话010")).top() - sb.value()) < 6
    assert sb.value() > 0
    sb.setValue(0)
    qapp.processEvents()
    w.append_proactive("刚收到")
    w._rebuild_chat_view_from_history()
    qapp.processEvents()
    text = view.toPlainText()
    assert text.count("对话") == 70 and text.count("刚收到") == 1
    assert text.index("对话000") < text.index("对话040") < text.index("对话069")
    assert len(w.history) == 51 and len(w.chat_store.all()) == 71


def test_prepend_during_stream_does_not_replace_old_messages(saved_chat, qapp):
    w = saved_chat
    w._current_bot_msg = Message(role="assistant", content="临时回复")
    w._streaming_anchor_pos = w._insert_placeholder(w._current_bot_msg)
    w.chat_view.verticalScrollBar().setValue(0)
    qapp.processEvents()
    w._current_bot_msg.content = "最终回复"
    w._refresh_streaming_message(finished=True)
    text = w.chat_view.toPlainText()
    assert text.count("对话") == 60 and "对话069" in text
    assert text.count("最终回复") == 1 and "临时回复" not in text


def test_voice_result_finds_its_original_page_after_context_trim(saved_chat, tmp_path, monkeypatch):
    w = saved_chat
    w.history[1].tools = [("mcp_voice_sing", "{}", "任务号：sing_test", "ok")]
    w._drop_oldest_history()
    assert len(w.history) == 50 and w._page_start == 40
    path = tmp_path / "voice.wav"
    path.touch()
    monkeypatch.setattr(w, "_finish_voice_run", lambda *args: None)
    redraws = []
    monkeypatch.setattr(w, "_rebuild_chat_view_from_history", lambda: redraws.append(True))
    w._voice_job_arrived({"id": "sing_test", "path": str(path)})
    assert not redraws
    w._view_history[-1].tools = [("mcp_voice_sing", "{}", "任务号：sing_latest", "ok")]
    w._voice_job_arrived({"id": "sing_latest", "path": str(path)})
    assert redraws == [True]
    assert not w._voice_arrived
    assert "对话001" not in w.chat_view.toPlainText()


def test_clear_screen_does_not_restore_pages_on_rebuild(saved_chat, qapp):
    w = saved_chat
    w._on_clear()
    w.append_proactive("新消息")
    w._rebuild_chat_view_from_history()
    w.chat_view.verticalScrollBar().setValue(0)
    qapp.processEvents()
    assert "对话" not in w.chat_view.toPlainText()
    assert "新消息" in w.chat_view.toPlainText()
    assert len(w.history) == len(w.chat_store.all()) == 71
