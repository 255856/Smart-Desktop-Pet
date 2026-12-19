"""流式设置必须反映在真实聊天控件上，不能等 done 或 TTS 完成才出字。"""
import asyncio
from types import SimpleNamespace

import pytest

from app.core.configuration.config import CharacterConfig, LLMConfig
from app.modules.chat.chat_store import ChatStore
from app.ui.chat_window import ChatWindow, Message
from app.ui.chat_window.worker import _AgentWorker


@pytest.fixture
def window(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr("app.ui.chat_window.ChatStore", lambda **kwargs: ChatStore(
        data_file=tmp_path / "chat.db", legacy_json=None))
    cw = ChatWindow(LLMConfig(stream=True), CharacterConfig(name="测试宠物"),
                     asr_enabled=False)
    cw.chat_view.clear()
    cw.history = []
    # 模拟语音已开启但音频一直没有准备好，文字仍应显示。
    cw.tts = object()
    cw._voice_auto_read_enabled = lambda: True
    cw._tts_drain_sentences = lambda text: None
    cw._reply_pacing_reset()
    cw._streaming_raw = ""
    cw._san_len = 0
    cw._streaming_san = ""
    cw._current_bot_msg = Message(role="assistant", content="")
    cw._streaming_anchor_pos = cw._insert_placeholder(cw._current_bot_msg)
    yield cw
    cw._current_bot_msg = None
    cw.close()
    cw.deleteLater()
    qapp.processEvents()


def test_worker_displays_partial_reply_before_done(window, monkeypatch):
    from app.ui.chat_window import reply_stream
    clock = [1.0]
    monkeypatch.setattr(reply_stream.time, "monotonic", lambda: clock[0])
    snapshots = []
    done = []
    tokens = ["主人", "今天记得休息"]

    from app.agents.runtime.events import AgentEvent
    class Agent:
        thread_id = "test"
        def run_sync_streaming(self, messages, *, context, cancel_check, on_event, plan=False):
            for token in tokens:
                on_event(AgentEvent("text", context.run_id, {"text": token}))
            on_event(AgentEvent("completed", context.run_id, {"text": "".join(tokens), "status": "chat"}))
        def close(self):
            pass

    def receive(token):
        clock[0] += 0.1
        window._on_chunk(token)
        assert not done
        snapshots.append(window.chat_view.toPlainText())

    worker = _AgentWorker(Agent(), [])
    worker.chunk.connect(receive)
    worker.done.connect(done.append)
    errors = []
    worker.failed.connect(errors.append)
    worker.run()
    assert not errors
    assert "主人" in snapshots[0] and tokens[1] not in snapshots[0]
    assert "".join(tokens) in snapshots[-1]
    assert done == ["".join(tokens)]


def test_short_tail_flushes_without_another_network_chunk(window, monkeypatch):
    from app.ui.chat_window import reply_stream
    clock = [1.0]
    monkeypatch.setattr(reply_stream.time, "monotonic", lambda: clock[0])
    window._on_chunk("主人")
    clock[0] += 0.01
    window._on_chunk("早点休息")
    clock[0] += 0.3
    window._on_typing_tick()
    assert "主人早点休息" in window.chat_view.toPlainText()


def test_burst_only_forwards_new_display_text(window, monkeypatch):
    from app.ui.chat_window import reply_stream
    clock = [1.0]
    monkeypatch.setattr(reply_stream.time, "monotonic", lambda: clock[0])
    sent = []
    window.streaming_chunk.connect(sent.append)
    window._on_chunk("晚饭")
    for part in ["吃", "什", "么"]:
        window._on_chunk(part)
    clock[0] += 0.3
    window._on_typing_tick()
    assert sent == ["晚饭", "晚饭吃什么"]
    assert "晚饭吃什么" in window.chat_view.toPlainText()


def test_idle_chat_only_samples_while_details_visible(qapp, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    lookups = []
    store = SimpleNamespace(count=lambda: lookups.append(1) or 42)
    chat = ChatWindow(LLMConfig(), CharacterConfig(name="小汐"),
                      memory_store=store, asr_enabled=False)
    try:
        chat.show()
        qapp.processEvents()
        assert not chat._typing_timer.isActive()
        assert not chat._status_timer.isActive()
        assert not lookups
        chat._details_action.setChecked(True)
        assert chat._status_timer.isActive()
        _wait_for_details(qapp, chat, "42 记忆")
        assert len(lookups) == 1
        chat.hide()
        assert not chat._status_timer.isActive()
        chat.show()
        assert chat._status_timer.isActive()
        chat._details_action.setChecked(False)
        assert not chat._status_timer.isActive()
    finally:
        chat.close()
        chat.deleteLater()
        qapp.processEvents()


def _wait_for_details(qapp, chat, expected):
    import time
    until = time.monotonic() + 2
    while expected not in chat._details_label.text() and time.monotonic() < until:
        qapp.processEvents()
        time.sleep(0.005)
    assert expected in chat._details_label.text()


def test_memory_refresh_does_not_block_or_overlap(window, qapp):
    import threading
    gate = threading.Event()
    entered = threading.Event()
    calls = []

    def count():
        calls.append(threading.current_thread())
        entered.set()
        if not gate.wait(1):
            raise TimeoutError
        return 12

    window.memory_store = SimpleNamespace(count=count)
    window.show()
    try:
        window._details_action.setChecked(True)
        assert entered.wait(1)
        assert len(calls) == 1 and calls[0] is not threading.current_thread()
        window.input_edit.insertPlainText("可以继续输入")
        window._update_session_details()
        assert "读取中" in window._details_label.text()
        assert window.input_edit.toPlainText() == "可以继续输入"
    finally:
        gate.set()
    _wait_for_details(qapp, window, "12 记忆")
    assert len(calls) == 1
    window.memory_store.count = lambda: (_ for _ in ()).throw(TimeoutError())
    window._update_session_details()
    _wait_for_details(qapp, window, "上次")
    assert "12" in window._details_label.text()
    window.memory_store.count = lambda: 0
    window._update_session_details()
    _wait_for_details(qapp, window, "0 记忆")


def test_offline_service_is_not_an_empty_memory(window, qapp):
    from app.agents.memory.memory_client import MemoryClient
    client = MemoryClient(cooldown=0)
    client._http = lambda *args: (_ for _ in ()).throw(TimeoutError())
    window.memory_store = client
    window.show()
    window._details_action.setChecked(True)
    _wait_for_details(qapp, window, "记忆暂不可用")
    assert "0 记忆" not in window._status_text()


def test_hidden_details_ignore_stale_result_and_reconnect(window, qapp):
    import threading
    import time
    gate = threading.Event()
    window.memory_store = SimpleNamespace(count=lambda: gate.wait(1) and 23)
    window.show()
    window._details_action.setChecked(True)
    window.hide()
    gate.set()
    until = time.monotonic() + 2
    while window._memory_pending and time.monotonic() < until:
        qapp.processEvents()
        time.sleep(.005)
    assert not window._memory_pending and not window._memory_retry.isActive()
    assert "23 记忆" not in window._details_label.text()
    window.memory_store = SimpleNamespace(count=lambda: 7)
    window.show()
    _wait_for_details(qapp, window, "7 记忆")


def test_chat_prepares_local_imports_once_on_first_real_input(window, monkeypatch):
    calls = []
    monkeypatch.setattr("app.ui.chat_window.prepare_chat_imports", lambda: calls.append(1))
    window.show()
    window.input_edit.setPlainText("没配置模型")
    assert not calls
    window.llm_cfg.api_key = "test"
    window.input_edit.setPlainText("/clear")
    window.input_edit.setPlainText("   ")
    assert not calls
    window.input_edit.setPlainText("你好")
    window.input_edit.insertPlainText("今天")
    assert calls == [1]


def test_typing_timer_stops_when_turn_finishes(window):
    window._generating = True
    window._set_composer_busy(True)
    assert window._typing_timer.isActive()
    window._release_turn_state()
    assert not window._typing_timer.isActive()


def test_reopen_shows_saved_chat_without_an_extra_greeting(qapp, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    store = ChatStore(data_file=tmp_path / "saved.db", legacy_json=None)
    store.add("user", "回家路上记得买牛奶")
    monkeypatch.setattr("app.ui.chat_window.ChatStore", lambda **kwargs: store)
    chat = ChatWindow(LLMConfig(), CharacterConfig(name="小汐"), asr_enabled=False)
    try:
        before = chat.chat_view.toPlainText()
        assert "回家路上记得买牛奶" in before
        assert "小汐" not in before
        chat._rebuild_chat_view_from_history()
        assert chat.chat_view.toPlainText() == before
    finally:
        chat.close()
        chat.deleteLater()
        qapp.processEvents()


def test_worker_completion_emotion_reaches_reply_signal(window):
    """真实 worker/meta/done/收尾链路；显式 sad 不应被正文「开心」覆盖。"""
    from app.agents.runtime.events import AgentEvent
    from app.modules.voice.character import Emotion
    window.tts = None
    window._voice_auto_read_enabled = lambda: False
    window._reply_pacing_on = False
    window._generating = True
    replies, errors = [], []
    window.reply_ready.connect(lambda *args: replies.append(args))
    class Agent:
        thread_id = "emotion-test"
        def run_sync_streaming(self, messages, *, context, on_event, **kwargs):
            on_event(AgentEvent("completed", context.run_id,
                               {"text": "今天本来很开心", "status": "chat", "emotion": "sad"}))
        def close(self):
            pass
    worker = _AgentWorker(Agent(), [])
    worker.meta.connect(window._on_meta)
    worker.done.connect(window._on_done)
    worker.failed.connect(errors.append)
    worker.run()
    assert not errors
    assert replies == [("今天本来很开心", Emotion.SAD, False)]
    assert window.chat_store.all()[-1].emotion == "sad"
    assert not window._reply_emotion_hint


def test_stream_switch_takes_effect_on_next_turn(window):
    window.llm_cfg.stream = False
    window._reply_pacing_reset()
    window._on_chunk("主人早点休息")
    window._on_typing_tick()
    assert "主人早点休息" not in window.chat_view.toPlainText()
    assert "主人早点休息" in window._streaming_html(finished=True)
    window.llm_cfg.stream = True
    window._reply_pacing_reset()
    window.chat_view.clear()
    window._current_bot_msg = Message(role="assistant", content="")
    window._streaming_raw = ""
    window._san_len = 0
    window._streaming_san = ""
    window._streaming_anchor_pos = window._insert_placeholder(window._current_bot_msg)
    window._on_chunk("下一轮立即显示")
    assert "下一轮立即显示" in window.chat_view.toPlainText()


def test_project_plan_and_stage_use_public_progress_card(window):
    window._on_meta("meta", {"event": "project_plan", "text": "1. 创建文件\n2. 运行检查"})
    window._on_meta("meta", {"event": "project_stage", "phase": "executing", "text": "执行 1/2：创建文件"})
    message = window._current_bot_msg
    assert message.thoughts == []
    assert len(message.project_progress) == 2
    html = window._msg_html(message)
    assert "项目计划与进度" in html and "执行 1/2" in html
    assert "思考过程" not in html
    for streaming, pacing in [(True, False), (True, True), (False, False)]:
        window.llm_cfg.stream = streaming
        window._reply_pacing_on = pacing
        assert "项目计划与进度" in window._streaming_html(finished=False)


def test_project_command_reaches_shared_agent_entry(window, monkeypatch):
    sent = []
    monkeypatch.setattr(window, "_quick_send", sent.append)
    window.input_edit.setPlainText("/project 做一个待办工具")
    window._on_send()
    assert sent == ["/project 做一个待办工具"]
    assert window.input_edit.toPlainText() == ""
    window._handle_command("/project")
    assert sent == ["/project 做一个待办工具"]
    assert "用法：/project" in window.chat_view.toPlainText()


def test_pet_does_not_jump_over_pacing_queue(window):
    window._reply_pacing_on = True
    sent = []
    window.streaming_chunk.connect(sent.append)
    window._on_chunk("第一句。第二句。还有")
    assert all("第二句" not in msg and "还有" not in msg for msg in sent)
    window._on_reply_pacer_tick()
    assert sent[-1] == "第一句。"
    window._on_reply_pacer_tick()
    assert sent[-1] == "第一句。第二句。还有"
    window._reply_pacer.stop()


def test_voice_does_not_replace_the_draft_or_send_pending_files(window, monkeypatch):
    window.char_cfg.voice_service_enabled = True
    window.input_edit.setPlainText("草稿")
    sent = []
    monkeypatch.setattr(window, "_quick_send", sent.append)
    window._on_speech_text("问一句")
    assert sent == ["问一句"]
    assert window.input_edit.toPlainText() == "草稿"


def test_unclear_voice_action_stays_local_and_preserves_draft(window, monkeypatch):
    window.char_cfg.voice_service_enabled = True
    window.input_edit.setPlainText("保留草稿")
    sent, notices = [], []
    monkeypatch.setattr(window, "_quick_send", sent.append)
    monkeypatch.setattr(window, "_append_system_msg", notices.append)
    window._on_speech_text("流浪器打開得盈並射鎖大飛魚")
    assert not sent and "尚未执行" in notices[0]
    assert window.input_edit.toPlainText() == "保留草稿"
    window._on_speech_text("在网易云音乐搜索爱错")
    assert sent == ["在网易云音乐搜索爱错"]


def test_cancelled_speech_cannot_return_late(window):
    window._tts_seq_next = 3
    window._pending_speak[2] = "过期"
    window._tts_prepare_inflight = 2
    window.stop_reading()
    window._reading_stopped = False
    window._on_sentence_ready(1, "过期")
    assert window._pending_speak == {}
    assert window._tts_seq_drain == 3
    assert not window._tts_prepare_inflight


def test_closing_window_keeps_run_until_application_exit(window, monkeypatch):
    ended = []
    monkeypatch.setattr(window, "_end_trace_run", lambda *args, **kw: ended.append(args))
    window._generating = True
    window.show()
    window.close()
    assert window._generating and not ended
    window.finish_background_runs()
    assert ended[0][0] == "cancelled"


@pytest.mark.parametrize("stopped,outcome,expected", [(False, "chat", True), (False, "failure", False),
                                                     (True, "chat", False)])
def test_chat_stop_and_error_do_not_start_open_microphone_window(window, stopped, outcome, expected):
    window._user_stopped = stopped
    window._runtime_outcome_status = outcome
    window._reply_pacing_on = False
    window._generating = True
    window.tts = None
    window._voice_auto_read_enabled = lambda: False
    ready = []
    window.streaming_done.connect(lambda: ready.append(window.allow_follow_up))
    window._on_done("收到。")
    assert ready == [expected]


def test_chat_and_desktop_share_one_import_thread(monkeypatch):
    from app.ui.chat_window import worker
    from unittest.mock import Mock
    thread = Mock()
    monkeypatch.setattr(worker, "_imports_started", False)
    monkeypatch.setattr(worker.threading, "Thread", thread)
    worker.prepare_chat_imports()
    worker.prepare_chat_imports()
    thread.return_value.start.assert_called_once_with()


def test_final_multiline_reply_matches_history_and_bubble(window):
    window.tts = None
    window._voice_auto_read_enabled = lambda: False
    window._reply_pacing_on = True
    window._generating = True
    sent = []
    window.streaming_chunk.connect(sent.append)
    answer = "水蒸发了。\n水汽凝结。\n雨水落下。"
    window._on_chunk(answer)
    window._on_done(answer)
    while window._reply_queue:
        window._reply_pacer.stop()
        window._on_reply_pacer_tick()
    assert sent[-1] == answer
    assert window.history[-1].content == answer
    assert window.chat_store.all()[-1].content == answer
