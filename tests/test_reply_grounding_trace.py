"""成功的外文工具答案要显示，失败状态和参数要完整落入运行记录。"""
from types import SimpleNamespace

import pytest

from app.core.configuration.config import CharacterConfig
from app.ui.chat_window import ChatWindow, Message


@pytest.fixture
def window(qapp, monkeypatch):
    cfg = SimpleNamespace(model='test', api_key='test', timeout=60)
    cw = ChatWindow(cfg, CharacterConfig(name='测试', persona='测试'),
                    'assets/sprites', asr_enabled=False)
    cw._current_bot_msg = Message(role='assistant', content='')
    cw._reply_pacing_on = False
    monkeypatch.setattr(cw, '_flush_tts_tail_to_prepare', lambda: None)
    monkeypatch.setattr(cw, '_wait_all_sentence_workers', lambda **kwargs: None)
    yield cw
    cw._trace_run_id = ''
    cw.close()


@pytest.mark.parametrize('status, expected', [('ok', 'Example Domain'),
                                             ('error', '操作没有成功')])
def test_final_reply_uses_only_successful_tool_grounding(window, status, expected):
    window._current_bot_msg.tools = [('fetch_url_text', '{}', 'Example Domain', status)]
    window._handle_done('Example Domain')
    assert expected in window._current_bot_msg.content


def test_trace_preserves_args_status_and_multiline_result(window):
    recorded = []
    window.trace = SimpleNamespace(record=lambda *args: recorded.append(args))
    window._trace_run_id = 'synthetic'
    result = '标题\nExample Domain\n' + '正文' * 100
    window._on_tool('fetch_url_text', '{"url":"https://example.com"}', result, 'ok')
    payload = next(args[2] for args in recorded if args[1]=='tool')
    assert payload['args'] == {'url': 'https://example.com'}
    assert payload['result'] == result
    assert payload['status'] == 'ok'
    assert payload['result_chars'] == len(result)
    assert payload['result_truncated'] is False
    window._trace_run_id = ''


def test_trace_result_limit_is_explicit(window):
    recorded = []
    window.trace = SimpleNamespace(record=lambda *args: recorded.append(args))
    window._trace_run_id = 'synthetic'
    window._on_tool('echo', '{}', 'x' * 12001, '')
    payload = next(args[2] for args in recorded if args[1]=='tool')
    assert len(payload['result']) == 12000
    assert payload['result_truncated'] is True
    assert payload['status'] == 'ok'
    window._trace_run_id = ''


def test_multimodal_title_uses_tool_prompt(window):
    window._on_tool('generate_image', '{"prompt":"海边的小猫"}',
                    'https://example.com/cat.png', 'ok')
    assert '图片: 海边的小猫' in window._current_bot_msg.content
