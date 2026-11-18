# -*- coding: utf-8 -*-
"""多步任务「只做一半」的纠正逻辑。"""
from __future__ import annotations

import asyncio

import pytest

from app.agents.prompting.intent import (count_request_actions)


# ------------------------------------------------------------ 分句计数


@pytest.mark.parametrize("text,expect", [
    ("查一下广州天气，提醒我明天带伞", 2),
    ("帮我搜一下十月新番，并打开B站", 2),
    ("搜一下最近的新闻，然后打开浏览器", 2),
    ("帮我查一下内存占用，然后列出进程", 2),
    ("帮我打开网易云音乐，顺便看看今天天气", 2),
    ("记一下我讨厌香菜，然后提醒我今晚吃饭", 2),
    # 单件事
    ("打开QQ", 1),
    ("1分钟后提醒我喝水", 1),
    ("提醒我吃药", 1),
    ("帮我记住我喜欢吃鸡蛋灌饼", 1),
    # 没有任何动作动词
    ("你好呀小汐", 0),
    ("我今天上班好累啊", 0),
    ("给我讲个笑话吧", 0),
    ("你觉得我这个人怎么样？", 0),
    ("晚安，明天见", 0),
    ("今天天气怎么样", 0),
    # 空输入不能炸
    ("", 0),
])
def test_count_request_actions(text, expect):
    assert count_request_actions(text) == expect, f"{text!r}"


def test_count_request_actions_handles_none():
    assert count_request_actions(None) == 0


# ------------------------------------------------------------ AgentLoop 侧


class _HalfClient:
    """只做第一件事就收尾——复现「查完天气忘了设提醒」。"""

    def __init__(self):
        self.calls = 0

    async def chat_stream_events(self, messages, tools=None, cancel_check=None,
                                 force_tool_use=False):
        self.calls += 1
        if self.calls == 1:
            yield "finish", {"content": "", "reason": "tool_calls", "tool_calls": [
                {"id": "w1", "name": "get_weather", "arguments": "{}"}]}
        elif self.calls == 2:
            # 主人要求两件事，只报了天气就要收尾
            yield "text", "广州今天晴天33度哦~"
            yield "finish", {"content": "广州今天晴天33度哦~",
                             "tool_calls": [], "reason": "stop"}
        elif self.calls == 3:
            yield "finish", {"content": "", "reason": "tool_calls", "tool_calls": [
                {"id": "r1", "name": "add_reminder", "arguments": "{}"}]}
        else:
            yield "text", "查好啦~天气晴33度，提醒也设好啦~"
            yield "finish", {"content": "查好啦~天气晴33度，提醒也设好啦~",
                             "tool_calls": [], "reason": "stop"}


class _Reg:
    def __init__(self, names):
        self._n = names

    def names(self):
        return self._n

    def to_openai(self):
        return [{"type": "function", "function": {"name": n}} for n in self._n]

    def execute(self, name, args):
        return "结果"


def _collect(agent, text):
    metas, tools, texts = [], [], []

    async def run():
        async for ev, *rest in agent.run([
            {"role": "system", "content": "你是桌宠"},
            {"role": "user", "content": text},
        ]):
            if ev == "meta":
                metas.append(rest[0])
            elif ev == "tool":
                tools.append(rest[0])
            elif ev == "text":
                texts.append(rest[0])

    asyncio.run(run())
    return metas, tools, texts










# ------------------------------------------------------ 空回复兜底（压测发现）



