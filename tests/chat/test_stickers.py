# -*- coding: utf-8 -*-
"""表情包（send_sticker）专项测试。

锁住四件事：

**目录是索引出来的** —— 表情包只来自本地已标注的 Emoji 索引
   （不下载、不新增素材文件）；
**工具便宜且诚实** —— 不联网、不调模型；发不出去就**如实报错**；
**气泡立刻出现** —— 工具结果一到就画成独立气泡，不等这一轮说完；
**图没了不画坏气泡** —— 解析不出来 / 文件不在就什么都不画。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

from app.core.qt.qt_compat import QApplication
app = QApplication.instance() or QApplication(sys.argv)

from app.core.configuration.config import CharacterConfig
from app.modules.chat import stickers as st
from app.modules.chat.stickers import (catalogue, catalogue_digest, get_sticker,
                                 normalize_emotion, parse_sticker_marker,
                                 pick_sticker, resolve_sticker_artifact,
                                 sticker_data_url)
from app.ui.chat_window import ChatWindow, Message


@pytest.fixture(scope="module", autouse=True)
def isolated_sticker_assets(tmp_path_factory):
    """索引与渲染使用临时小图，不读取用户的素材或聊天数据。"""
    import base64
    root = tmp_path_factory.mktemp("sticker_assets")
    png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+j9c0AAAAASUVORK5CYII=")
    import json
    items = []
    for emotion, label in st.EMOTION_LABELS.items():
        for index in range(1, 5):
            path = root / f"{emotion}_{index}.png"
            path.write_bytes(png)
            items.append({"id":path.stem, "path":path.name, "emotion":emotion,
                "label":f"{label} {index}", "keywords":[label], "description":label, "enabled":True})
    (root / "index.json").write_text(json.dumps({"items":items}), encoding="utf-8")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(st, "emoji_root", lambda: root)
        yield
    st._CATALOGUE_CACHE.pop(str(root), None)


def _cw(name: str = "小汐") -> ChatWindow:
    llm_cfg = type("L", (), {"model": "test", "api_key": "test"})()
    return ChatWindow(llm_cfg, CharacterConfig(name=name, persona=""),
                       asr_enabled=False)


def _registry():
    from app.agents.tools import build_default_tools

    class _S:
        def get(self, *a, **k):
            return None

        def stats_summary(self):
            return "stub"

    return build_default_tools(state=_S(), reminders=None, memory=None,
                               items=None)


# ---------------------------------------------------------------------------
# 目录：只索引**已有**素材
# ---------------------------------------------------------------------------

def test_catalogue_is_built_from_existing_assets():
    """目录只包含索引内已经存在的本地图。"""
    cat = catalogue()
    assert cat, "临时表情包索引未加载"
    sprites = st.emoji_root().resolve()
    for sticker in cat.values():
        assert Path(sticker.file).is_file(), f"{sticker.id} 的图不在"
        assert Path(sticker.file).resolve().is_relative_to(sprites), (
            f"{sticker.id} 的图不在素材目录里")
        assert sticker.file.suffix == ".png"
    # 8 种情绪都在（happy/sad/anger/fear/doubt/pride/shy/surprise）
    emotions = {s.emotion for s in cat.values()}
    assert {"happy", "sad", "anger", "fear", "doubt", "pride", "shy",
            "surprise"} <= emotions, emotions


def test_catalogue_entry_shape():
    """目录形状：id -> {file, emotion, label, frames}。"""
    cat = catalogue()
    sid = sorted(cat)[0]
    data = cat[sid].to_dict()
    assert {"id", "emotion", "label", "file", "description", "keywords", "kind"} <= set(data)
    assert data["id"] == sid
    assert data["file"]
    assert data["kind"] == "static"
    assert data["label"]


def test_catalogue_digest_lists_ids():
    """摘要里能看到每个情绪和它的 id（工具描述靠它）。"""
    digest = catalogue_digest()
    assert "已标注" in digest and "query" in digest


def test_generated_image_click_opens_retained_preview(tmp_path):
    from PIL import Image
    from app.ui.chat_window import Message
    from app.core.qt.qt_compat import QUrl, QApplication
    cw = _cw()
    picture = tmp_path / '生成图片 (原图).png'
    Image.new('RGB', (640, 480), 'blue').save(picture)
    try:
        cw._msg_html(Message('assistant', '生成好了', tools=[('generate_image','{}',picture.as_uri(),'ok')]))
        # 实际产物经过嵌图转换后，点击仍使用本地原图，避免巨大 data URL。
        text = cw._inline_local_images_to_data_url(f'![生成图]({picture.as_uri()})')
        html = cw._render_markdown(text)
        import re, gc
        key = re.search(r'href="#img-([^"]+)"', html)[1]
        assert cw._img_open_map[key] == picture.as_uri()
        cw._on_chat_anchor_clicked(QUrl('#img-'+key))
        gc.collect()
        QApplication.processEvents()
        assert len(cw._image_popups) == 1
        preview = next(iter(cw._image_popups))
        assert preview.isVisible() and preview.valid
        preview.zoom(2)
        assert preview.label.width() == 1280
        preview.close()
    finally:
        cw.close()


def test_gif_animates_in_chat_and_preview_and_stops_when_hidden(tmp_path):
    from PIL import Image
    from PyQt5.QtTest import QTest
    from app.core.qt.qt_compat import QApplication, QTextBrowser, QTextDocument, QUrl
    from app.ui.widgets.chat_images import ChatAnimations, ImagePreview
    gif = tmp_path / '动图.gif'
    Image.new('RGB',(32,32),'red').save(gif,save_all=True,
        append_images=[Image.new('RGB',(32,32),'blue')],duration=[120,120],loop=0)
    browser = QTextBrowser()
    animations = ChatAnimations(browser)
    resource = animations.register(gif)
    browser.setHtml(f'<img src="{resource}" width="160" height="160">')
    browser.resize(240,240)
    browser.show()
    try:
        QApplication.processEvents()
        animations.sync()
        assert len(animations.movies) == 1
        movie = next(iter(animations.movies.values()))
        assert movie.frameCount() == 2
        seen = set()
        painted = set()
        for _ in range(8):
            QTest.qWait(60)
            image = browser.document().resource(QTextDocument.ImageResource,QUrl(resource))
            seen.add(image.pixelColor(5,5).name())
            painted.add(browser.viewport().grab().toImage().pixelColor(20,20).name())
        assert len(seen) == 2
        assert len(painted) == 2
        preview = ImagePreview(gif.as_uri(), browser)
        preview.show()
        QTest.qWait(60)
        assert preview.movie is not None
        preview.close()
        browser.hide()
        animations.sync()
        assert not animations.movies
    finally:
        browser.close()
        browser.deleteLater()


def test_model_decides_sticker_without_random_gate_and_sends_once():
    from app.modules.chat.sticker_policy import sticker_turn
    tool = _registry().get('send_sticker')
    with sticker_turn('fixture-model-decides', '今天真开心') as turn:
        assert turn.allowed
        first = tool.fn(query='开心')
        assert parse_sticker_marker(first)
        assert not parse_sticker_marker(tool.fn(query='难过'))
    with sticker_turn('fixture-model-decides', '继续聊天') as turn:
        assert turn.allowed and turn.previous_sent
        assert not parse_sticker_marker(tool.fn(query='太空推进剂'))
        assert not parse_sticker_marker(tool.fn(sticker_id=parse_sticker_marker(first)))
    with sticker_turn('fixture-background', '开心', user=False) as turn:
        assert not turn.allowed and not parse_sticker_marker(tool.fn(query='开心'))


def test_index_builder_only_numbers_target_pack_and_keeps_manual_labels(tmp_path):
    import json
    from PIL import Image
    from scripts.emoji.build_index import build
    source = tmp_path / 'dafeiyu-512'
    source.mkdir()
    gif = source / '001-开心.gif'
    Image.new('RGB',(16,16),'red').save(gif,save_all=True,
        append_images=[Image.new('RGB',(16,16),'blue')],duration=100,loop=0)
    picture = tmp_path / '001.png'
    Image.new('RGB',(16,16),'green').save(picture)
    original_gif, original_picture = gif.read_bytes(), picture.read_bytes()
    (source/'来源与许可说明.txt').write_text('保留许可说明',encoding='utf-8')
    (tmp_path/'index.json').write_text(json.dumps({'items':[{'id':'001',
        'path':'dafeiyu-512/001-开心.gif','label':'开心','description':'开心',
        'keywords':['开心'],'character':'大肥鱼','kind':'animated','enabled':True,
        'width':16,'height':16,'source':'dafeiyu-512/001-开心.gif'}]}),encoding='utf-8')
    (tmp_path/'README.md').write_text('|001|[开心](docs/001.gif)|表达开心与高兴|常用|\n',encoding='utf-8')
    index = build(tmp_path,number_files=True)
    assert len(index['items']) == 1
    mapped = index['items'][0]
    assert (mapped['id'], mapped['path'], mapped['label']) == ('001', '动态/001.gif', '开心')
    assert set(mapped) == {'id','path','label','keywords','character'}
    assert st.get_sticker('001',root=tmp_path).kind == 'animated'
    assert (tmp_path/'动态/001.gif').read_bytes() == original_gif and not source.exists()
    assert (tmp_path/'动态/来源与许可说明.txt').read_text('utf-8') == '保留许可说明'
    assert picture.read_bytes() == original_picture
    assert (tmp_path/'静态').is_dir() and not any((tmp_path/'静态').iterdir())
    mapped.update(description='手工标注的开心', keywords=['好耶'])
    # 用户以后自行标注其他素材时，刷新这套 GIF 不能覆盖手工映射。
    index['items'].append({'id':'101','path':'001.png','label':'喝水',
        'keywords':['喝水'],'character':'其他角色'})
    (tmp_path/'index.json').write_text(json.dumps(index),encoding='utf-8')
    rebuilt = build(tmp_path,number_files=True)
    assert len(rebuilt['items']) == 2
    assert rebuilt['items'][0]['keywords'] == ['好耶']
    assert rebuilt['items'][0]['description'] == '手工标注的开心'
    assert st.search_stickers('喝水',root=tmp_path)[0].id == '101'
    assert picture.read_bytes() == original_picture
    assert not st.search_stickers('量子引擎',root=tmp_path)
    # 精简索引默认启用，但用户手动禁用仍须生效。
    rebuilt['items'][0]['enabled'] = False
    rebuilt['items'][0].pop('description')
    (tmp_path/'index.json').write_text(json.dumps(rebuilt),encoding='utf-8')
    assert st.get_sticker('001',root=tmp_path) is None
    refreshed = build(tmp_path)['items'][0]
    assert refreshed['enabled'] is False
    assert 'description' not in refreshed


def test_real_agent_can_choose_and_send_sticker(monkeypatch):
    from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
    from langchain_core.messages import AIMessage
    from app.agents.llm import provider
    from app.agents.runtime.langchain_agent import LangChainAgent, LangChainAgentConfig
    from app.agents.tools import ToolRegistry
    from app.agents.tools._sticker import register
    from app.core.configuration.config import LLMConfig
    class Model(FakeMessagesListChatModel):
        def bind_tools(self, tools, **kwargs):
            return self
    model = Model(responses=[AIMessage(content='',tool_calls=[{'id':'expression',
        'name':'send_sticker','args':{'query':'开心'}}]),AIMessage(content='今天真开心。[happy]')])
    monkeypatch.setattr(provider,'create_model',lambda *a, **kw:model)
    reg = ToolRegistry()
    register(reg)
    agent = LangChainAgent(LLMConfig(api_key='fixture'),reg,'测试',thread_id='expression-model',
                          cfg=LangChainAgentConfig(enable_checkpointer=False))
    agent._memory_block = lambda *a:''
    events = []
    try:
        agent.run_sync_streaming([{'role':'user','content':'今天真开心'}],on_event=events.append)
        tool = next(e for e in events if e.kind == 'tool')
        assert tool.payload['status'] == 'ok'
        assert parse_sticker_marker(tool.payload['content'])
        assert '今天真开心' in events[-1].payload['text']
    finally:
        agent.close()


def test_pick_sticker_by_id_and_by_emotion():
    """按 ID 或语义选择；没有查询或没有匹配时不发送。"""
    cat = catalogue()
    sid = sorted(cat)[0]
    assert pick_sticker(sticker_id=sid).id == sid
    assert pick_sticker(emotion="happy").emotion == "happy"
    assert pick_sticker(emotion="开心").emotion == "happy"
    assert pick_sticker(emotion="生气").emotion == "anger"
    assert pick_sticker() is None
    assert pick_sticker(query="不存在的完全无关关键词") is None


def test_normalize_emotion_aliases():
    """中文 / 别名都认；认不出来就返回空串（不瞎猜）。"""
    assert normalize_emotion("angry") == "anger"
    assert normalize_emotion("害怕") == "fear"
    assert normalize_emotion("") == ""
    assert normalize_emotion("confused") == ""


def test_get_sticker_unknown_returns_none():
    assert get_sticker("no_such_sticker") is None
    assert get_sticker("") is None


# ---------------------------------------------------------------------------
# 产物解析：解析不出来 / 文件没了 -> 空（不画坏图）
# ---------------------------------------------------------------------------

def test_resolve_artifact_from_result_marker():
    art = resolve_sticker_artifact("send_sticker", "{}", "已发送。[sticker:happy_2]")
    assert art["id"] == "happy_2"
    assert art["emotion"] == "happy"
    assert art["exists"] is True
    assert Path(art["path"]).is_file()


def test_resolve_artifact_from_args():
    art = resolve_sticker_artifact("send_sticker", '{"sticker_id": "sad_1"}', "")
    assert art == {}  # 参数不能冒充成功发送回执。


def test_resolve_artifact_other_tool_is_empty():
    assert resolve_sticker_artifact("open_app", "{}", "好了") == {}


def test_resolve_artifact_unknown_id_is_empty():
    """id 不认识 -> 解析不出来 -> 界面不画气泡。"""
    assert resolve_sticker_artifact("send_sticker", '{"sticker_id": "nope"}', "") == {}


def test_resolve_artifact_missing_file_reports_not_exists(tmp_path, monkeypatch):
    """图没了 -> exists=False（界面据此不画坏气泡）。"""
    source = get_sticker("happy_1")
    fake = tmp_path / "missing.png"
    from dataclasses import replace
    monkeypatch.setattr(st, "get_sticker", lambda *a: replace(source, file=fake))
    art = resolve_sticker_artifact("send_sticker", "", "[sticker:happy_1]")
    assert not art["exists"]


def test_sticker_data_url_missing_file_is_empty(tmp_path):
    assert sticker_data_url(tmp_path / "nope.png") == ""


def test_parse_sticker_marker():
    assert parse_sticker_marker("发了。[sticker:happy_3]") == "happy_3"
    assert parse_sticker_marker("没有标记") == ""


# ---------------------------------------------------------------------------
# 工具：注册 / 便宜 / 诚实
# ---------------------------------------------------------------------------

def test_send_sticker_tool_is_registered():
    reg = _registry()
    assert "send_sticker" in reg.names()
    tool = reg.get("send_sticker")
    assert tool is not None
    assert "表情包" in tool.description


def test_send_sticker_tool_sends_existing_file():
    """成功时：结果里有标记，标记指向的图**真的存在**。"""
    tool = _registry().get("send_sticker")
    out = tool.fn(emotion="happy")
    assert "已发送" in out
    sid = parse_sticker_marker(out)
    assert sid
    stk = get_sticker(sid)
    assert stk is not None and Path(stk.file).is_file()


def test_send_sticker_tool_unknown_id_is_error():
    """不认识的 id -> **如实报错**（不糊弄，也不假装发了）。"""
    tool = _registry().get("send_sticker")
    out = tool.fn(sticker_id="no_such_sticker")
    assert out.startswith("错误：")
    assert parse_sticker_marker(out) == ""


def test_send_sticker_tool_unknown_emotion_is_error():
    tool = _registry().get("send_sticker")
    out = tool.fn(emotion="confused")
    assert "不发送" in out and not parse_sticker_marker(out)


def test_send_sticker_tool_missing_file_is_error(tmp_path, monkeypatch):
    """图没了 -> 报错，**不发**（气泡端也就没有坏图）。"""
    tool = _registry().get("send_sticker")
    from dataclasses import replace
    source = get_sticker("happy_1")
    cat = {source.id: replace(source, file=tmp_path / "missing.png")}
    monkeypatch.setattr(st, "catalogue", lambda root=None: cat)
    out = tool.fn(sticker_id=source.id)
    assert out.startswith("错误：")
    assert not parse_sticker_marker(out)


def test_send_sticker_tool_does_not_touch_network(monkeypatch):
    """便宜：不联网（socket 一碰就炸，工具照样跑完）。"""
    import socket

    def _boom(*a, **k):
        raise AssertionError("表情包工具不该联网")

    monkeypatch.setattr(socket, "socket", _boom)
    monkeypatch.setattr(socket, "create_connection", _boom)
    tool = _registry().get("send_sticker")
    assert "已发送" in tool.fn(emotion="happy")


# ---------------------------------------------------------------------------
# 界面：独立气泡 + 立刻出现 + 坏了不画
# ---------------------------------------------------------------------------

def test_sticker_bubble_html_contains_image():
    """A2：气泡里真的有图（data URL）+ 名字。"""
    cw = _cw()
    art = resolve_sticker_artifact("send_sticker", "", "[sticker:happy_1]")
    html = cw._sticker_bubble_html(art)
    assert "sticker-bubble" in html
    assert "data:image/png;base64," in html
    assert "开心" in html


def test_sticker_bubble_missing_file_is_empty():
    """A4：图没了 -> 不画（没有坏掉的空图）。"""
    cw = _cw()
    art = {"id": "x", "emotion": "happy", "label": "开心 1",
           "path": str(ROOT / "assets" / "Emoji" / "missing.png"),
           "exists": False}
    assert cw._sticker_bubble_html(art) == ""


def test_sticker_shows_up_immediately_as_its_own_bubble():
    """A3：工具结果一到就画成**独立气泡**，不等这一轮说完。"""
    cw = _cw()
    cw._handle_sticker_tool("send_sticker", '{"emotion": "happy"}',
                            "已发送表情包「开心 1」。[sticker:happy_1]", "ok")
    # 注意：Qt 的 toHtml() 会把 class 换成内联样式，所以查**气泡里的文字**
    # （表情包名字）和图片资源，而不是 class 名。
    assert "开心 1" in cw.chat_view.toPlainText(), "表情包没立刻出现在聊天里"
    assert "base64" in cw.chat_view.toHtml(), "气泡里没有图片"


def test_sticker_bubble_not_duplicated_inside_message():
    """已经单独画过的，同一条消息里**不再画一遍**。"""
    cw = _cw()
    result = "已发送表情包「开心 1」。[sticker:happy_1]"
    cw._handle_sticker_tool("send_sticker", '{"emotion": "happy"}', result, "ok")
    msg = Message(role="assistant", content="给你看~",
                  tools=[("send_sticker", '{"emotion": "happy"}', result, "ok")])
    assert "sticker-bubble" not in cw._msg_html(msg)


def test_sticker_bubble_in_history_message():
    """历史回放：老消息里的表情包照样画出来（落在消息里）。"""
    cw = _cw()
    msg = Message(role="assistant", content="给你看~",
                  tools=[("send_sticker", '{"emotion": "happy"}',
                          "已发送表情包「开心 1」。[sticker:happy_1]", "ok")])
    assert "sticker-bubble" in cw._msg_html(msg)


def test_sticker_bubble_survives_streaming_refresh():
    """流式占位气泡刷新时，表情包**不能被一起擦掉**。"""
    cw = _cw()
    cw._current_bot_msg = Message(role="assistant", content="正在说…")
    cw._streaming_anchor_pos = cw._insert_placeholder(cw._current_bot_msg)
    cw._handle_sticker_tool("send_sticker", '{"emotion": "happy"}',
                            "已发送表情包「开心 1」。[sticker:happy_1]", "ok")
    cw._refresh_streaming_message()
    assert "开心 1" in cw.chat_view.toPlainText(), "刷新占位气泡把表情包擦了"
    assert cw._streaming_anchor_pos is not None


def test_sticker_failed_tool_shows_no_bubble():
    """工具失败 -> 不画气泡（工具块里已经标红）。"""
    cw = _cw()
    cw._handle_sticker_tool("send_sticker", '{"sticker_id": "nope"}',
                            "错误：没有这种表情包", "error")
    assert "sticker-bubble" not in cw.chat_view.toHtml()
    assert "sticker-cap" not in cw.chat_view.toHtml()


def test_sticker_image_can_be_clicked_to_enlarge():
    """点图看大图：走聊天里普通图片那套 img-open 锚点。"""
    cw = _cw()
    art = resolve_sticker_artifact("send_sticker", "", "[sticker:happy_1]")
    html = cw._sticker_bubble_html(art)
    assert "#img-" in html, "表情包没有点开看大图的入口"
    key = html.split("#img-")[1].split('"')[0]
    assert key in cw._img_open_map
    url = cw._img_open_map[key]
    assert url.startswith("file:///")
    from app.core.qt.qt_compat import QUrl
    assert Path(QUrl(url).toLocalFile()).is_file()


def test_on_tool_draws_the_sticker_bubble_right_away():
    """走真实的 _on_tool 入口：气泡立刻出现，且消息里不再画第二遍。"""
    cw = _cw()
    cw._current_bot_msg = Message(role="assistant", content="")
    result = "已发送表情包「开心 1」。[sticker:happy_1]"
    cw._on_tool("send_sticker", '{"emotion": "happy"}', result, "ok")
    assert "开心 1" in cw.chat_view.toPlainText(), "表情包没立刻出现在聊天里"
    assert "sticker-bubble" not in cw._msg_html(cw._current_bot_msg), (
        "同一条消息里又画了一遍表情包")

