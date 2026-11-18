# -*- coding: utf-8 -*-
"""整轮预算（turn budget）专项测试。

锁住这次修的问题：**整轮对话卡死**。

实测故障（A3 / E1 / C1重跑 / D1 四次）：发出消息后 150~202 秒**一个字都没有**，
进程空闲，界面上只有一个不会动的三点。成因：
  · standard 后端走 LangChainAgent 自带的 ChatOpenAI，它的 timeout 只约束
    **单次读**（app/agents/runtime/langchain_agent.py），不是整轮预算；
  · chat.request_timeout_s（默认 20）只给了轻量后端的 LLMClient。
→ standard 路径**没有任何「一轮最多等多久」**。

这里锁住四条：
  预算超时 → 本轮立刻结束 + `_generating` 复位 + 如实告知主人 + 一行日志
  线程退出却没 emit done/failed → 兜底复位（绝不永久「生成中」）
  `_generating` 为真时**不静默吞**主人的消息（明说一句）
  预算配置读不到也能跑（get(key, default)；0 = 关掉）
"""
from __future__ import annotations

import logging
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]

from app.core.qt.qt_compat import QApplication
app = QApplication.instance() or QApplication(sys.argv)

from app.core.configuration.config import CharacterConfig
from app.ui.chat_window.turn import ReplyTurn
from app.ui.chat_window import (
    ChatWindow, Message,
    _turn_budget_seconds,
    _TURN_FIRST_TOKEN_DEFAULT_S, _TURN_BUDGET_DEFAULT_S,
)


def test_turn_budget_counts_from_start_and_progress_does_not_renew_it():
    turn = ReplyTurn(first_token_s=10, budget_s=30)
    turn.start(100)
    assert turn.timeout_ms(first=True, now=105) == 10000
    assert turn.note_progress(105)
    assert turn.timeout_ms(first=False, now=105) == 25000
    assert not turn.note_progress(110)
    assert turn.timeout_ms(first=False, now=110) == 20000
    turn.ended = True
    turn.start(200)
    assert not turn.ended and not turn.first_progress_at
    turn.budget_s = 0
    assert turn.timeout_ms(first=False, now=201) is None


@pytest.fixture(autouse=True)
def _no_asr_native_load(monkeypatch):
    """挡住 ASR 预热真加载 CTranslate2（Windows 上会崩进程）。"""
    from app.modules.voice import asr as asr_mod
    monkeypatch.setattr(asr_mod.SpeechRecognizer, "_get_model",
                        lambda self, *a, **k: None, raising=False)


def _cw(name: str = "小汐", persona: str = "") -> ChatWindow:
    llm_cfg = type("L", (), {"model": "test", "api_key": "test"})()
    return ChatWindow(llm_cfg, CharacterConfig(name=name, persona=persona),
                      "assets/sprites", asr_enabled=False)


def _begin_fake_turn(cw: ChatWindow) -> None:
    """造出「一轮正在跑」的样子：占位气泡 + 生成中 + 已挂预算闸。"""
    cw.chat_view.clear()
    cw._current_bot_msg = Message(role="assistant", content="")
    cw._streaming_raw = ""
    cw._san_len = 0
    cw._streaming_san = ""
    cw._streaming_anchor_pos = cw._insert_placeholder(cw._current_bot_msg)
    cw._generating = True
    cw.send_btn.setEnabled(False)
    cw.stop_btn.setVisible(True)
    cw._turn.ended = False
    cw._turn.aborted = False
    cw._turn.started_at = time.time()
    cw._turn.first_progress_at = 0.0
    cw._arm_turn_budget(first=True)


# ---------------------------------------------------------------------------
# 预算超时：本轮结束 + 复位 + 如实告知 + 可诊断日志
# ---------------------------------------------------------------------------

def test_budget_timeout_ends_turn_and_resets_generating(caplog):
    """整轮预算到点 → 本轮**结束**，_generating 复位（主人能立刻发下一句）。"""
    cw = _cw()
    _begin_fake_turn(cw)
    assert cw._generating
    with caplog.at_level(logging.WARNING):
        cw._on_turn_budget_exceeded()
    assert cw._generating is False, "预算超时后还挂在「生成中」——下一句永远发不出去"
    assert not cw._turn_budget_timer.isActive(), "超时了预算闸还在跑"
    assert cw.send_btn.isEnabled(), "发送按钮没恢复"
    assert not cw.stop_btn.isVisibleTo(cw), "停止按钮没隐藏"
    # 如实告知主人（不许静默结束）
    text = cw.chat_view.toPlainText()
    assert "这轮太久了我先停下" in text, text
    # 日志留一行可诊断信息
    joined = " ".join(r.getMessage() for r in caplog.records)
    assert "整轮预算超时" in joined, joined
    assert "backend=" in joined and "已等" in joined, joined


def test_budget_timeout_does_not_prefix_error_marker():
    """超时不是「错误」：不许给主人看红色 [错误] 前缀（那是运维话术）。"""
    cw = _cw()
    _begin_fake_turn(cw)
    cw._on_turn_budget_exceeded()
    text = cw.chat_view.toPlainText()
    assert "[错误]" not in text, text


def test_budget_timeout_is_noop_when_idle():
    """没在跑的时候预算闸响了不能乱动状态（守卫幂等）。"""
    cw = _cw()
    cw._generating = False
    cw._on_turn_budget_exceeded()          # 不抛、不改状态
    assert cw._generating is False
    assert cw.send_btn.isEnabled()


def test_first_progress_switches_to_whole_turn_budget():
    """第一个进展（首字/工具/思考）→ 换成整轮预算，不再按首字预算判死。"""
    cw = _cw()
    _begin_fake_turn(cw)
    assert not cw._turn.first_progress_at
    cw._note_turn_progress()
    assert cw._turn.first_progress_at > 0
    # 再来的进展不会把闸重新拉长
    first = cw._turn.first_progress_at
    cw._note_turn_progress()
    assert cw._turn.first_progress_at == first


def test_arm_budget_respects_zero_means_off(monkeypatch):
    """配置写 0 = 这条闸关掉（不挂定时器，不会误杀）。"""
    cw = _cw()
    cw._turn.first_token_s = 0.0
    cw._turn.budget_s = 0.0
    cw._arm_turn_budget(first=True)
    assert not cw._turn_budget_timer.isActive()
    cw._arm_turn_budget(first=False)
    assert not cw._turn_budget_timer.isActive()


# ---------------------------------------------------------------------------
# 线程退出但没有收尾事件 → 兜底复位（绝不永久「生成中」）
# ---------------------------------------------------------------------------

def test_worker_finished_without_done_resets_generating():
    """worker 线程退了、done/failed 都没来（emit 前就崩了）→ 必须强制复位。"""
    cw = _cw()
    _begin_fake_turn(cw)
    cw._turn.ended = False          # 这一轮压根没进收尾
    cw._on_worker_finished()
    assert cw._generating is False, "线程退出后仍永久「生成中」"
    assert cw.send_btn.isEnabled()


def test_worker_finished_does_not_break_delayed_finalize():
    """正常收尾（含逐句投递的延迟收尾）不受兜底闸影响。"""
    cw = _cw()
    _begin_fake_turn(cw)
    cw._turn.ended = True           # done 已经来过，只是还没 finalize 完
    cw._on_worker_finished()
    assert cw._generating is True, "兜底闸把手动延迟的收尾状态提前清了"


def test_failed_body_without_bubble_still_resets():
    """没有占位气泡时走失败分支也不能抛异常（抛了就再没人复位状态）。"""
    cw = _cw()
    cw.chat_view.clear()
    cw._current_bot_msg = None
    cw._generating = True
    cw._turn.ended = False
    cw._finish_turn_failed("测试用错误")
    assert cw._generating is False
    assert "测试用错误" in cw.chat_view.toPlainText()


# ---------------------------------------------------------------------------
# 生成中收到新消息：**不许静默吞**
# ---------------------------------------------------------------------------

def test_quick_send_while_generating_tells_user():
    """上一轮还在跑 → 明说一句（原来直接 return，看起来像消息被吃了）。"""
    cw = _cw()
    cw.chat_view.clear()
    cw._generating = True
    cw._quick_send("再帮我查个东西")
    text = cw.chat_view.toPlainText()
    assert "我还在想上一句" in text, text
    # 这句话不能被塞进历史（模型没看见过，别让下一轮上下文撒谎）
    assert "再帮我查个东西" not in [m.content for m in cw.history]


def test_on_send_while_generating_tells_user_and_keeps_text():
    """点发送被挡住时要说话，而且输入框里的字**不能**被清掉。"""
    cw = _cw()
    cw.chat_view.clear()
    cw._generating = True
    cw.input_edit.setPlainText("在吗")
    cw._on_send()
    text = cw.chat_view.toPlainText()
    assert "我还在想上一句" in text, text
    assert cw.input_edit.toPlainText() == "在吗", "输入框被清了，主人得重打一遍"


# ---------------------------------------------------------------------------
# 配置兼容：读不到新键也能跑
# ---------------------------------------------------------------------------

def test_turn_budget_defaults_when_config_has_no_keys():
    """config.yaml 里没写这两个键 → 用默认值，不硬依赖配置。"""
    assert _turn_budget_seconds(None, None) == (
        _TURN_FIRST_TOKEN_DEFAULT_S, _TURN_BUDGET_DEFAULT_S)
    assert _turn_budget_seconds(None, {}) == (
        _TURN_FIRST_TOKEN_DEFAULT_S, _TURN_BUDGET_DEFAULT_S)


def test_turn_budget_reads_yaml_chat_section():
    """config.yaml 的 chat 段写了就用写的值。"""
    assert _turn_budget_seconds(None, {"first_token_timeout_s": 12,
                                       "turn_budget_s": 240}) == (12.0, 240.0)


def test_turn_budget_prefers_config_object_field():
    """以后 ChatConfig 加了同名字段 → 以对象字段为准（yaml 只当兜底）。"""
    ns = SimpleNamespace(first_token_timeout_s=8)
    assert _turn_budget_seconds(ns, {"first_token_timeout_s": 99})[0] == 8.0


def test_turn_budget_bad_value_falls_back_to_default():
    """写了个读不懂的值 → 回落默认值，不能变成 0（0 是「关掉」，太危险）。"""
    assert _turn_budget_seconds(None, {"first_token_timeout_s": "abc"})[0] == (
        _TURN_FIRST_TOKEN_DEFAULT_S)
    assert _turn_budget_seconds(None, {"turn_budget_s": 0})[1] == 0.0

def test_real_timer_ends_silent_turn_by_itself(monkeypatch):
    """端到端：真挂上定时器，模型一个字都不回 → 到点本轮**自己**结束。

    这条不直接调 _on_turn_budget_exceeded，而是真的让 QTimer 响一次 ——
    证明「卡死」现在会被时间兜住，而不是只能等人去点停止。
    """
    cw = _cw()
    cw._turn.first_token_s = 1.0        # 1 秒没进展就判死（测试里别真等 45 秒）
    cw._turn.budget_s = 3.0
    _begin_fake_turn(cw)
    assert cw._generating
    started = time.time()
    while time.time() - started < 10:
        app.processEvents()
        time.sleep(0.02)
        if not cw._generating:
            break
    elapsed = time.time() - started
    assert cw._generating is False, "定时器到点了，本轮还挂在「生成中」"
    assert elapsed < 8, f"预算 1 秒却等了 {elapsed:.1f} 秒"
    assert "这轮太久了我先停下" in cw.chat_view.toPlainText()
