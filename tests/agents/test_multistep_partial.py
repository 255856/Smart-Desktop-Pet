# -*- coding: utf-8 -*-
"""多动作输入的意图计数。"""
from __future__ import annotations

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
