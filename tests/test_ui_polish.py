"""界面美化与体验收口的回归（令牌表、深色映射、各窗口收口）。"""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def test_light_and_dark_token_tables_have_same_keys():
    from app.core.qt.ui_theme import DARK, LIGHT
    assert set(LIGHT) == set(DARK), LIGHT.keys() ^ DARK.keys()


def test_theme_translate_maps_new_tokens_and_rgba(qapp):
    from app.core.qt.ui_theme import DARK, LIGHT
    from app.ui.theme_manager import install_theme

    # 用共享的 ThemeManager（install_theme），不要自己 new 一个：
    # ThemeManager 会往 QApplication 装事件过滤器并起 30s 定时器，
    # 额外一个管理器会把后续用例里的窗口样式表又改回深色（跨用例污染）。
    manager = install_theme("dark")
    try:
        css = (f"color: {LIGHT['bubble-bg']}; "
               f"background: {LIGHT['input-focus-bg']}; "
               "background: rgba(255,255,255,242);")
        out = manager.translate(css)
        assert DARK["bubble-bg"] in out
        assert DARK["input-focus-bg"] in out
        # rgba 的 rgb 命中令牌时也要换成深色对应色，alpha 保留
        assert f"rgba({int(DARK['bubble-bg'][1:3], 16)},{int(DARK['bubble-bg'][3:5], 16)}," \
               f"{int(DARK['bubble-bg'][5:7], 16)},242)" in out
    finally:
        install_theme("light")
