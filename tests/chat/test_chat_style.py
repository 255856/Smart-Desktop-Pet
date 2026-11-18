"""聊天样式回归。"""

import re
from pathlib import Path


from tests.support.colors import _contrast_ratio


ROOT = Path(__file__).resolve().parents[2]


def test_chat_input_has_explicit_tab_order():
    """聊天窗输入区要按「输入框 → 附件 → 生成 → 语音 → 发送」排 Tab 顺序。"""
    src = (ROOT / "app/ui/chat_window/__init__.py").read_text("utf-8")
    assert "setTabOrder" in src, "输入区没有设 Tab 顺序"
    for widget in ("input_edit", "upload_btn", "media_btn", "mic_btn", "send_btn"):
        assert widget in src, f"Tab 顺序里少了 {widget}"
    chain = re.findall(r"setTabOrder\(self\.(\w+),\s*self\.(\w+)\)", src)
    assert ("input_edit", "upload_btn") in chain, "输入框之后不是附件按钮"
    assert ("upload_btn", "media_btn") in chain, "附件按钮之后不是生成按钮"
    assert ("media_btn", "mic_btn") in chain, "生成按钮之后不是语音按钮"
    assert ("mic_btn", "send_btn") in chain, "语音按钮之后不是发送按钮"


def test_avatar_char_contrast_meets_readability():
    """头像圆圈里的字（@bg）压头像底色，两个主题都要 ≥ 4.5:1。"""
    from app.core.qt.ui_theme import DARK, LIGHT

    for table in (LIGHT, DARK):
        for key in ("accent", "accent-d", "blue"):
            ratio = _contrast_ratio(table["bg"], table[key])
            assert ratio >= 4.5, (
                f"{key} {table[key]} 压 @bg 只有 {ratio:.2f}:1")


def test_avatar_gradient_uses_readable_pair():
    """bot 头像渐变要用 accent → accent-d。

    原来的 accent-lt → accent 渐变，浅端 accent-lt 压 @bg 只有 2.35:1，
    圆圈里的字看不清。
    """
    src = (ROOT / "app/ui/chat_window/__init__.py").read_text("utf-8")
    assert '_theme_color("accent-lt")' not in src, \
        "头像渐变起点不能是 accent-lt（@bg 压它浅色只有 2.35:1）"
    assert '_theme_color("accent-d")' in src, "头像渐变要用 accent → accent-d"


def test_user_bubble_is_not_fixed_85_percent_width():
    """用户气泡不该是 85% 固定宽的整条色带（只写一个「好」字也占半屏）。"""
    src = (ROOT / "app/ui/chat_window/rendering.py").read_text("utf-8")
    assert 'width="85%"' not in src, "用户气泡不该是 85% 固定宽的整条色带"


def test_rendered_user_bubble_has_no_percentage_width(qapp):
    """渲染出来的用户气泡不许再带百分比宽度。"""
    from app.ui.chat_window.message import Message
    from app.ui.chat_window.rendering import MessageRendering

    class _Stub(MessageRendering):
        _BUBBLE_STYLE_USER = (
            "background:#F2E4E7;border:1px solid #E4DDD5;padding:10px 14px;"
            "color:#302E2D;font-size:11pt;line-height:1.7;")

        def _render_markdown(self, text, width=0, image_map=None):
            return "<p>%s</p>" % text

    html = _Stub()._msg_html(Message(role="user", content="好", ts=0))
    assert "<table align=\"right\"" in html, "用户气泡要靠右"
    assert not re.search(r'width="[0-9.]+%"', html), \
        f"渲染出来的气泡还带百分比宽度：{html[:200]}"


def test_recording_button_uses_semantic_token():
    """录音高亮改用语义令牌，不再写死粉色。"""
    src = (ROOT / "app/ui/chat_window/__init__.py").read_text("utf-8")
    assert "@red" in src, "录音按钮没有走语义令牌"
    assert "background-color: #ffcccc" not in src


def test_recording_button_state_is_distinguishable():
    """录音态底色跟常态底色要差得开（≥ 3:1），按钮文字也要看得清。"""
    from app.core.qt.ui_theme import DARK, LIGHT

    for table in (LIGHT, DARK):
        ratio = _contrast_ratio(table["red"], table["card"])
        assert ratio >= 3.0, (
            f"录音态底色 {table['red']} 压常态底色 {table['card']} 只有 {ratio:.2f}:1")
        text_ratio = _contrast_ratio(table["bg"], table["red"])
        assert text_ratio >= 4.5, (
            f"录音态文字 {table['bg']} 压底色 {table['red']} 只有 {text_ratio:.2f}:1")


LOWER_BUBBLE_BG = "#f2e4e7"


LOWER_BUBBLE_BORDER = "#e4ddd5"


LOWER_TEXT = "#302e2d"


def test_chat_md_palette_comes_from_token_table():
    """聊天正文调色板从令牌表取（改名不改值 → 外观零变化）。"""
    from app.core.qt.ui_theme import DARK, LIGHT
    from app.ui import ui_style

    for key, value in ui_style._CHAT_MD_LIGHT.items():
        token = "chat-" + key.replace("_", "-")
        assert token in LIGHT, f"令牌表里缺 {token}"
        assert LIGHT[token] == value, f"{token} 的浅色值变了"
    for key, value in ui_style._CHAT_MD_DARK.items():
        token = "chat-" + key.replace("_", "-")
        assert DARK[token] == value, f"{token} 的深色值变了"


def test_chat_color_map_still_maps_bubble_colors():
    """chat_color_map 还要能把已排版消息重新着色。"""
    from app.core.qt.ui_theme import DARK, LIGHT
    from app.ui import ui_style

    mapping = ui_style.chat_color_map("light", "dark")
    assert mapping[LOWER_BUBBLE_BG].lower() == DARK["accent-bg"].lower()
    assert mapping[LOWER_BUBBLE_BORDER].lower() == DARK["card-border"].lower()
    assert mapping[LOWER_TEXT].lower() == DARK["text"].lower()
    reverse = ui_style.chat_color_map("dark", "light")
    assert reverse[DARK["accent-bg"].lower()].lower() == LIGHT["accent-bg"].lower()
