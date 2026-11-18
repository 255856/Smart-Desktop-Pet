# -*- coding: utf-8 -*-
"""CoT 吃光输出预算 → 主人看不到答案 → 重问一次。

背景
----
MiniMax-M3 把英文思维链以 <think>...</think> 塞在 message.content 里，
而 **CoT 的 token 计入 max_tokens**：CoT 比输出预算还长 → 回复在 CoT 中间
被截断 → 清洗管线把 CoT 剥光 → 主人只看到兜底话术（看不到任何答案）。

这里锁住四件事
--------------
客户端认得出「整轮只有思维链」（finish 事件里的 cot_only 标记）；
AgentLoop 收到标记后**重问一次**（最多一次），重问用更大的输出预算；
正常回复**不触发**重问；低中文那条重试跟这条**互斥**（不会连发两次）；
重问不动 system 消息（前缀缓存不失效）+ 可见答案里永远没有 CoT。
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app.agents.prompting.reply_guard import (_EMPTY_REPLY_FALLBACKS)
from app.agents.llm.response import (is_cot_only_reply, is_low_cjk_reply, load_output_budget, sanitize_text)
from app.core.configuration.config import LLMConfig  # noqa: E402

# 一段典型的英文思维链（MiniMax-M3 的真实风格）
COT = ("We need answer Chinese in persona, short but this is technical. "
       "Need to explain asyncio.gather vs create_task, mention blocking IO, "
       "event loop, etc. Let's draft carefully and then output the answer.")

#: CoT 被预算截断后的典型形态：只有开标签，没有闭标签，也没有可见正文
COT_TRUNCATED = "<think>" + COT


# --------------------------------------------------------------------------
# 离线假客户端
# --------------------------------------------------------------------------

class _FakeResp:
    """假的 httpx 流式响应。"""

    status_code = 200

    def __init__(self, lines: list[str]):
        self._lines = lines

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def aiter_lines(self):
        for line in self._lines:
            yield line

    async def aread(self) -> bytes:
        return b""

    async def aclose(self) -> None:
        return None


class _FakeHttp:
    """假的 httpx.AsyncClient（只实现 stream）。"""

    def __init__(self, lines: list[str]):
        self.lines = lines
        self.sent: list[dict] = []

    def stream(self, method, url, json=None, headers=None):
        self.sent.append(json)
        return _FakeResp(self.lines)

    async def aclose(self) -> None:
        return None


def _sse(chunks: list[str], finish_reason: str = "stop") -> list[str]:
    """把若干 content chunk 拼成 SSE 行。"""
    lines = []
    for c in chunks:
        lines.append("data: " + json.dumps(
            {"choices": [{"delta": {"content": c}}]}))
    lines.append("data: " + json.dumps(
        {"choices": [{"delta": {}, "finish_reason": finish_reason}]}))
    lines.append("data: [DONE]")
    return lines






class _ScriptedClient:
    """按脚本逐轮返回的假 client（离线，不发网络请求）。

    turns: [{"text": str, "cot_only": bool}]
    text  = 客户端 yield 出去的**已清洗**正文（跟真实客户端一致）
    """

    def __init__(self, turns: list[dict]):
        self.turns = list(turns)
        self.calls = 0
        self.max_tokens_seen: list = []
        self.messages_seen: list = []

    async def chat_stream_events(self, messages, tools=None, cancel_check=None,
                                 force_tool_use=False, max_tokens=None):
        self.calls += 1
        self.max_tokens_seen.append(max_tokens)
        self.messages_seen.append([dict(m) for m in messages])
        turn = self.turns[min(self.calls - 1, len(self.turns) - 1)]
        text = turn.get("text") or ""
        if text:
            yield "text", text
        yield "finish", {"content": text, "tool_calls": [],
                         "cot_only": bool(turn.get("cot_only"))}


class _EmptyRegistry:
    """空工具表（走不到任何工具分支）。"""

    def names(self):
        return []

    def to_openai(self):
        return []

    def execute(self, name, args):
        return ""




# --------------------------------------------------------------------------
# 判据函数
# --------------------------------------------------------------------------

class TestIsCotOnlyReply:
    def test_only_think_block_is_cot_only(self):
        assert is_cot_only_reply("<think>" + COT + "</think>")

    def test_truncated_think_block_is_cot_only(self):
        """预算在 CoT 中间用完 —— 闭标签都没有，照样是 CoT-only。"""
        assert is_cot_only_reply(COT_TRUNCATED)

    def test_think_plus_visible_answer_is_not_cot_only(self):
        assert not is_cot_only_reply(
            "<think>" + COT + "</think>主人，今天的 asyncio 关键在于……")

    def test_plain_chinese_reply_is_not_cot_only(self):
        assert not is_cot_only_reply("唔……主人今天辛苦啦~")

    def test_english_without_think_tag_is_not_cot_only(self):
        """没有 think 标签的英文回复归「低中文占比」那条重试管，不归这里。"""
        assert not is_cot_only_reply("Hello there, how are you doing today?")

    def test_empty_is_not_cot_only(self):
        assert not is_cot_only_reply("")
        assert not is_cot_only_reply("   ")


# --------------------------------------------------------------------------
# 客户端：finish 事件里的 cot_only 标记
# --------------------------------------------------------------------------



# --------------------------------------------------------------------------
# AgentLoop：重问一次
# --------------------------------------------------------------------------



# --------------------------------------------------------------------------
# 正常回复不受影响 + 两条重试互斥（A3 / A4）
# --------------------------------------------------------------------------

class TestNormalRepliesAreNotAffected:




    def test_cot_only_requires_a_think_tag(self):
        """CoT-only 的判据必须有 think 标签；没有标签的英文归低中文那条。"""
        assert is_cot_only_reply("<think>abc</think>")
        assert not is_cot_only_reply("abc")
        assert is_low_cjk_reply("abc")

    def test_the_two_predicates_can_overlap_but_the_agent_does_not_stack(self):
        """两个判据在**原始文本**上可能同时成立（英文 CoT 中文占比也低）。

        但 AgentLoop 里两条重试是互斥的：低中文那条判的是**清洗后**的文本
        （CoT-only 的回复清洗后是空的，压根进不去那条分支），
        并且那条分支还显式带了 `not cot_only` 兜底。
        """
        assert is_low_cjk_reply("<think>abc</think>")     # 原始文本：两条都成立
        assert is_cot_only_reply("<think>abc</think>")
        # 清洗之后 CoT 被剥光 → 低中文那条拿到的是空串 → 判不出来
        assert sanitize_text("<think>abc</think>") == ""
        assert not is_low_cjk_reply(sanitize_text("<think>abc</think>"))


# --------------------------------------------------------------------------
# CoT 不许漏进正文（A5：可见答案里永远没有思维链）
# --------------------------------------------------------------------------



# --------------------------------------------------------------------------
# 清洗管线（A5）
# --------------------------------------------------------------------------

class TestCleaningStillStripsThink:
    def test_sanitize_strips_think_block(self):
        cleaned = sanitize_text("<think>" + COT + "</think>喵~主人今天也要加油哦")
        assert "<think>" not in cleaned
        assert "We need answer" not in cleaned
        assert "主人今天也要加油哦" in cleaned

    def test_truncated_think_block_strips_to_nothing(self):
        cleaned = sanitize_text(COT_TRUNCATED)
        assert cleaned == ""
        assert "<think>" not in cleaned
