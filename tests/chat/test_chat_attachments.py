"""Uploaded bytes must reach model requests, with local path and size boundaries."""
import base64
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.core.configuration.config import CharacterConfig
from app.ui.chat_window import ChatWindow, Message
from app.ui.chat_window.attachments import MAX_TEXT_BYTES, model_content, text_attachment


@pytest.fixture
def window(qapp, monkeypatch, tmp_path):
    cw = ChatWindow(SimpleNamespace(model='test', api_key='test', timeout=60),
                    CharacterConfig(name='测试', persona='测试'), 'assets/sprites',
                    asr_enabled=False)
    uploads = tmp_path / 'uploads'
    uploads.mkdir()
    monkeypatch.setattr(cw, '_uploads_dir', lambda: uploads)
    monkeypatch.setattr(cw, '_kickoff_llm', lambda: None)
    yield cw
    cw.close()


def test_uploaded_image_reaches_model_as_bytes(window, tmp_path):
    path = tmp_path / '测试 (图).png'
    raw = b'\x89PNG\r\n\x1a\nsynthetic'
    path.write_bytes(raw)
    window._handle_uploaded_files([path])
    window.input_edit.setPlainText('请看图')
    window._on_send()
    message = window._build_clean_messages_for_llm()[-1]
    assert isinstance(message.content, list)
    image = next(p['image_url']['url'] for p in message.content if p['type'] == 'image_url')
    assert base64.b64decode(image.split(',', 1)[1]) == raw
    assert '请看图' in message.content[0]['text']
    assert 'file:///' not in message.content[0]['text']
    assert isinstance(window.history[-1].content, str)
    assert 'data:image/png;base64,' in window._inline_local_images_to_data_url(window.history[-1].content)


def test_uploaded_text_reaches_model_content(window, tmp_path):
    path = tmp_path / 'input.txt'
    path.write_text('项目代号松鼠，周三交付。', encoding='utf8')
    window._handle_uploaded_files([path])
    window._on_send()
    assert '项目代号松鼠，周三交付。' in window._build_clean_messages_for_llm()[-1].content


def test_user_link_outside_uploads_and_assistant_links_cannot_read_files(tmp_path):
    path = tmp_path / 'private.png'
    path.write_bytes(b'secret')
    uploads = tmp_path / 'uploads'
    uploads.mkdir()
    content = f'![image]({path.as_uri()})'
    assert model_content('user', content, uploads) == content
    assert model_content('assistant', content, tmp_path) == content
    assert model_content('user', '![image](file://server/share/image.png)', uploads).endswith('image.png)')


def test_missing_image_is_explicit(tmp_path):
    content = f'![image]({(tmp_path / "missing.png").as_uri()})'
    assert '不可读取' in model_content('user', content, tmp_path)


def test_multibyte_text_truncation_preserves_valid_prefix(tmp_path):
    path = tmp_path / 'input.txt'
    path.write_text('中文' * 100, encoding='utf8')
    block, consumed = text_attachment(path, 7)
    assert '中文' in block and '截断' in block
    assert consumed == 7


def test_binary_attachment_is_explicit(tmp_path):
    path = tmp_path / 'input.pdf'
    path.write_bytes(b'not a supported document')
    block, consumed = text_attachment(path, MAX_TEXT_BYTES)
    assert '暂不支持' in block and consumed == 0


def test_text_budget_shared_across_uploads(window, tmp_path):
    paths = [tmp_path / f'{i}.txt' for i in range(2)]
    for path in paths:
        path.write_text('a' * MAX_TEXT_BYTES, encoding='utf8')
    window._handle_uploaded_files(paths)
    window._on_send()
    content = window._build_clean_messages_for_llm()[-1].content
    assert content.count('a') == MAX_TEXT_BYTES
    assert '上限' in content


def test_hallucination_cleanup_also_embeds_uploaded_images(window):
    path = window._uploads_dir() / 'image.png'
    path.write_bytes(b'synthetic')
    window.history = [Message(role='assistant', content='已打开浏览器'),
                      Message(role='user', content=f'![image]({path.as_uri()})')]
    assert isinstance(window._build_clean_messages_for_llm()[-1].content, list)


def test_image_turn_trace_goal_stays_text(window, monkeypatch, tmp_path):
    from app.core.configuration.config import (LLMConfig)
    from app.agents.runtime.trace import TraceRecorder
    from app.ui.chat_window import _StreamWorker

    path = window._uploads_dir() / 'image.png'
    path.write_bytes(b'synthetic')
    window.history = [Message(role='user', content=f'![image]({path.as_uri()})\n请看图')]
    window.llm_cfg = LLMConfig(api_key='test-key')
    window.trace = TraceRecorder(tmp_path / 'trace.db')
    monkeypatch.setattr(_StreamWorker, 'start', lambda self: None)
    ChatWindow._kickoff_llm(window)
    assert isinstance(window.trace.list_runs()[0]['goal'], str)
    assert '请看图' in window.trace.list_runs()[0]['goal']
