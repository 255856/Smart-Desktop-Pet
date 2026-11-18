"""主题转换必须保留语义，不能再次改写已解析的令牌色。"""
from app.core.qt.ui_theme import DARK, LIGHT
from app.ui.theme_manager import install_theme


def test_token_color_can_equal_another_light_color(qapp, monkeypatch):
    manager = install_theme("dark")
    try:
        monkeypatch.setitem(DARK, "bubble-bg", LIGHT["text"])
        assert manager.translate("background: @bubble-bg;") == f"background: {LIGHT['text']};"
    finally:
        install_theme("light")


def test_semantic_rgba_stays_unchanged_like_semantic_hex(qapp):
    manager = install_theme("dark")
    try:
        # 这是聊天文件大小的语义色；遗留 QSS 反查不应把它认成界面底色。
        style = "color: #92400e; background: rgba(146,64,14,128);"
        assert manager.translate(style) == style
    finally:
        install_theme("light")
