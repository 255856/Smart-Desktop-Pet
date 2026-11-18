"""按功能合并的回归用例。"""

import os
from pathlib import Path
from app.core.qt.qt_compat import QTextCursor
from app.core.configuration.config import CharacterConfig, LLMConfig
from app.ui.chat_window import ChatWindow, Message


ROOT = Path(__file__).resolve().parents[2]




os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')


def _cw(tmp_path):
    from app.core.configuration.config import CharacterConfig
    from app.ui.chat_window import ChatWindow
    return ChatWindow(type('L', (), {'model': 't', 'api_key': 't'})(),
                      CharacterConfig(name='dfy', persona=''), 'assets/sprites',
                      asr_enabled=False)


def test_the_name_sits_on_the_same_side_as_its_bubble(qapp, tmp_path):
    """名字必须跟气泡同侧（主人的在右、她的在左）—— QQ 那样。

    踩过的坑：Qt 富文本里 CSS 的 text-align 盖不住「插入时继承来的块对齐」，
    上一条是右对齐（主人）时，下一条（她的）名字会跟着右对齐 → 名字和气泡分家。
    """
    from app.ui.chat_window import Message
    cw = _cw(tmp_path)
    cw.resize(760, 500)
    cw.show()
    cw.chat_view.clear()
    cw._render_message(Message(role='user', content='sing me a song'))
    cw._render_message(Message(role='assistant', content='好嘞，这就唱'))
    qapp.processEvents()
    qapp.processEvents()
    doc = cw.chat_view.document()
    xs = []
    texts = []
    b = doc.begin()
    while b.isValid():
        cur = QTextCursor(doc)
        cur.setPosition(b.position())
        xs.append(cw.chat_view.cursorRect(cur).x())
        texts.append(b.text())
        b = b.next()
    # 主人：名字和话都在右边；她：名字和话都在左边
    user_label = next(i for i, t in enumerate(texts) if '主人' in t)
    user_body = next(i for i, t in enumerate(texts) if 'sing me a song' in t)
    asst_label = next(i for i, t in enumerate(texts) if 'dfy' in t)
    asst_body = next(i for i, t in enumerate(texts) if '好嘞' in t)
    assert xs[user_label] > xs[user_body] - 400, (xs, texts)
    assert xs[asst_label] < 200, (xs, texts)
    assert xs[asst_body] < 200, (xs, texts)


def test_tool_steps_show_what_she_is_doing(qapp, tmp_path):
    """步骤行要写**状态**（读取中 / 写入中 / 合成中），不只是工具名。

    工具名后面的中文说明**不要**（owner：查看本机音色/唱几句这种不要）。
    """
    from app.ui.chat_window.utils import tool_phase
    assert tool_phase('recall_memory') == '读取中'
    assert tool_phase('remember_fact') == '写入中'
    assert tool_phase('write_file') == '写入中'
    assert tool_phase('read_file') == '读取中'
    assert tool_phase('web_search') == '检索中'
    assert tool_phase('mcp_voice_sing') == '合成中'
    assert tool_phase('open_app') == '启动中'
    assert tool_phase('some_unknown_tool') == '执行中'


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


def test_input_box_starts_at_two_lines_and_grows(qapp, tmp_path):
    """输入框：两行高度起步，输入多了才长高（底部不留大片空白）。"""
    from app.core.configuration.config import CharacterConfig
    from app.ui.chat_window import ChatWindow
    cw = ChatWindow(type('L', (), {'model': 't', 'api_key': 't'})(),
                    CharacterConfig(name='dfy', persona=''), 'assets/sprites',
                    asr_enabled=False)
    cw.resize(760, 500)
    cw.show()
    qapp.processEvents()
    edit = cw.input_edit
    two_lines = cw._input_min_height
    assert edit.minimumHeight() == two_lines, edit.minimumHeight()
    assert edit.height() <= two_lines * 1.6, edit.height()
    # 塞 6 行 → 应该长高，但不超过上限
    edit.setPlainText(NL.join(['第 %d 行' % i for i in range(6)]))
    qapp.processEvents()
    grew = edit.height()
    assert grew > two_lines, (grew, two_lines)
    assert grew <= two_lines * 3 + 2, grew


NL = chr(10)
