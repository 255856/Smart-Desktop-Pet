"""失败回复结束后，等待动画不得再次改写聊天内容。"""
from app.core.configuration.config import CharacterConfig, LLMConfig
from app.ui.chat_window import ChatWindow, Message


def test_failed_reply_stops_repainting_after_clear(qapp, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    chat = ChatWindow(LLMConfig(), CharacterConfig(name="验收"), tmp_path / "sprites",
                      asr_enabled=False, cfg_path=str(tmp_path / "config.yaml"))
    try:
        chat._generating = True
        chat._current_bot_msg = Message(role="assistant", content="")
        chat._streaming_anchor_pos = chat._insert_placeholder(chat._current_bot_msg)
        chat._streaming_raw = ""
        chat._on_failed("本地测试网络失败")
        assert chat._streaming_anchor_pos is None
        assert "本地测试网络失败" in chat.chat_view.toPlainText()
        chat._on_clear()
        text = chat.chat_view.toPlainText()
        for _ in range(4):
            chat._on_typing_tick()
        assert chat.chat_view.toPlainText() == text
        assert not chat._generating and chat.send_btn.isEnabled()
    finally:
        chat.close()
        chat.deleteLater()
        qapp.processEvents()
