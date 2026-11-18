# -*- coding: utf-8 -*-
"""如实性守卫：语音任务刚失败过，回复里不许说「搞定了」。

实测现场：某单在「人声分离」失败后，主人问「还需要多久」，
模型回了「好的，已经帮主人搞定啦~」—— 这是一句假话。
工具描述里写了不许这么说，但模型不一定听，所以收尾处兜一道。
"""
from __future__ import annotations

import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

from app.ui.chat_window.turn import ReplyTurn
from app.ui.chat_window import ChatWindow  # noqa: E402


class _Dummy:
    _SUCCESS_CLAIM_RE = ChatWindow._SUCCESS_CLAIM_RE
    _HONEST_HINT_RE = ChatWindow._HONEST_HINT_RE
    _honesty_guard_voice_claim = ChatWindow._honesty_guard_voice_claim

    def __init__(self, turn_start=100.0, content="原回复"):
        self._turn = ReplyTurn(started_at=turn_start)
        self._current_bot_msg = types.SimpleNamespace(content=content)


def _parsed(text):
    return types.SimpleNamespace(text=text)


def test_success_claim_after_failure_is_rewritten():
    d = _Dummy()
    d._last_voice_failure = ("job1", "人声分离失败：torch 导入报错", 200.0)  # 本轮开始之后失败的
    p = _parsed("好的，已经帮主人搞定啦~")
    d._honesty_guard_voice_claim(p)
    assert p.text.startswith("这次没唱成"), p.text
    assert "人声分离失败" in p.text
    assert d._current_bot_msg.content == p.text


def test_honest_reply_is_left_alone():
    d = _Dummy()
    d._last_voice_failure = ("job1", "下载失败：下载停滞", 200.0)
    for text in ["这次没唱成：下载停滞", "还没好，卡在分离人声", "失败了，我等下再试"]:
        p = _parsed(text)
        d._honesty_guard_voice_claim(p)
        assert p.text == text, (text, p.text)


def test_failure_before_this_turn_does_not_touch_reply():
    d = _Dummy(turn_start=300.0)
    d._last_voice_failure = ("job1", "下载失败", 200.0)   # 本轮开始之前的失败
    p = _parsed("已经帮你搞定啦")
    d._honesty_guard_voice_claim(p)
    assert p.text == "已经帮你搞定啦"


def test_no_failure_recorded_is_noop():
    d = _Dummy()
    d._last_voice_failure = None
    p = _parsed("已经搞定啦")
    d._honesty_guard_voice_claim(p)
    assert p.text == "已经搞定啦"
