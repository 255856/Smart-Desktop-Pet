# -*- coding: utf-8 -*-
"""open_website 会先探可达性（本机连不上 YouTube/X/Twitter）。"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def test_probe_reachable_flags_blocked_hosts(qapp, monkeypatch):
    """连不上的站点 → False；连得上的 → True。"""
    from app.engine.tools import _system

    class _Resp:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def _ok(*a, **k):
        return _Resp()

    def _fail(*a, **k):
        raise OSError("blocked")

    monkeypatch.setattr("urllib.request.urlopen", _ok)
    assert _system._probe_reachable("https://www.bilibili.com") is True
    monkeypatch.setattr("urllib.request.urlopen", _fail)
    assert _system._probe_reachable("https://www.youtube.com/x") is False
    # 非 http → 不探
    assert _system._probe_reachable("ftp://x/y") is None


def test_open_website_refuses_unreachable_url(qapp, monkeypatch):
    """连不通的网址**别让主人点** —— 直接说清楚。"""
    from app.engine.tools import _system

    opened = []
    monkeypatch.setattr(_system, "_probe_reachable", lambda *a, **k: False)
    monkeypatch.setattr(_system.webbrowser, "open", lambda u: opened.append(u) or True)
    out = str(_system.open_website("https://www.youtube.com/watch?v=x"))
    assert "连不通" in out, out
    assert not opened, opened


def test_open_website_opens_reachable_url(qapp, monkeypatch):
    from app.engine.tools import _system

    opened = []
    monkeypatch.setattr(_system, "_probe_reachable", lambda *a, **k: True)
    monkeypatch.setattr(_system.webbrowser, "open", lambda u: opened.append(u) or True)
    out = str(_system.open_website("https://www.bilibili.com"))
    assert "已在浏览器打开" in out, out
    assert opened, opened


def test_search_description_mentions_blocked_sites(qapp):
    """搜索工具要说清哪些站点本机连不上（模型才知道该给哪个链接）。"""
    from app.engine.tools import _search

    reg = _search.register  # noqa: F401
    from app.engine.tools._core import ToolRegistry
    r = ToolRegistry()
    _search.register(r)
    t = r._tools["web_search"]
    assert "YouTube" in t.description, t.description[:200]
