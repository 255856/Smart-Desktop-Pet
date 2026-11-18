"""现场回归：反思回复被删空 + 重试刷屏 + tool_choice 空转。"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

from app.agents.llm.response import (sanitize_text as _sanitize_reply)
from app.agents.llm.response import (_is_pollution_sentence, sanitize_text)


# =============================================================================
# 反思语境不得被当成工具独白删空
# =============================================================================

@pytest.mark.parametrize("text", [
    "哎呀，被主人发现了呢~以后小汐会注意的，做了什么就老老实实调用工具，不再假装了啦~",
    "主人对不起，我之前不该假装调用工具，已经改掉了~",
    "我下次不会再假装调工具了，真的会好好调~",
    "以后我老老实实调用工具，主人看着就好~",
])
def test_reflection_about_tools_survives(text):
    """这条整句必须原样送到主人眼前。"""
    out = _sanitize_reply(text)
    assert out.strip(), f"反思回复被删空了：{text!r}"
    # 必须基本完整，不能只剩尾巴
    assert len(out) >= len(text) * 0.6, f"被削得只剩片段：{out!r}（原文 {text!r}）"


@pytest.mark.parametrize("text", [
    "让我调用 open_app 工具来打开它",
    "我应该使用 web_search 工具搜索一下",
    "这应该用 calculate 工具算",
])
def test_tool_monologue_is_no_longer_rewritten(text):
    """工具独白不再由清洗管线删除（业主裁决「没必要硬限制」）。

    判「这句在说工具」是猜模型意图，实测连「主人说今天会下雨」「让我看看。」
    都会整句删。工具独白改由 prompt 层（【任务执行协议】+ 最终轮禁用工具）拦，
    清洗管线只删模型工件。<think> / 情绪标签 / schema 回显行照旧必删。
    """
    assert sanitize_text(text, is_final=True) == text, text
    assert _is_pollution_sentence(text) is False, text


def test_normal_reply_unaffected():
    for t in ("好的主人，我已经帮主人打开QQ啦~", "主人今天辛苦啦~",
              "嗯嗯，我知道了，下次不会了~"):
        assert _sanitize_reply(t).strip() == t, t


# =============================================================================
# 重试提示每轮只弹一次
# =============================================================================

def test_retry_notice_is_shown_once_per_turn():
    """连续 5 轮 force_retry 只能产生 1 张提示卡。"""
    from app.ui.chat_window import ChatWindow

    shown = []

    class _W:
        """只借用 ChatWindow._on_meta 的重试分支，不起真窗口。"""
        _retry_notice_shown = False
        trace = None
        _trace_run_id = None
        _current_bot_msg = None

        def _append_system_msg(self, text):
            shown.append(text)

    from app.ui.chat_window import ChatWindow as _C
    w = _W()
    _C._on_meta(w, "meta", {"event": "force_retry", "reason": "第 1 轮未调用工具"})
    for i in range(2, 6):
        _C._on_meta(w, "meta", {"event": "force_retry",
                                "reason": f"第 {i} 轮未调用工具"})
    assert len(shown) == 1, f"应只提示一次，实际 {len(shown)} 次：{shown}"
    assert "调用工具" in shown[0]

    # 新一轮用户消息要重新允许提示
    w._retry_notice_shown = False
    _C._on_meta(w, "meta", {"event": "force_retry", "reason": "新一轮"})
    assert len(shown) == 2, "新一轮对话应重新提示一次"


def test_retry_notice_notice_wording_has_no_false_promise():
    """提示语不能说「自动重试一次」——可能重试很多次，不能骗人。"""
    from app.ui.chat_window import ChatWindow
    shown = []

    class _W:
        _retry_notice_shown = False
        trace = None
        _trace_run_id = None
        _current_bot_msg = None

        def _append_system_msg(self, text):
            shown.append(text)

    ChatWindow._on_meta(_W(), "meta", {"event": "force_retry", "reason": "x"})
    assert "一次" not in shown[0], shown[0]


# =============================================================================
# tool_choice 空转记忆（按模型、进程级）
# =============================================================================





# =============================================================================
# 真实调用路径
# =============================================================================

TOOLS = [{
    "type": "function",
    "function": {
        "name": "add_reminder",
        "description": "设置提醒",
        "parameters": {"type": "object",
                       "properties": {"text": {"type": "string"}},
                       "required": ["text"]},
    },
}]




def _drain(c):
    import asyncio

    async def go():
        out = []
        async for ev, data in c.chat_stream_events(
                [{"role": "user", "content": "30分钟后提醒我喝水"}],
                tools=TOOLS, force_tool_use=True):
            out.append((ev, data))
        return out
    return asyncio.run(go())




