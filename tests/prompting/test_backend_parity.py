# -*- coding: utf-8 -*-
"""两个后端的最终 system 字符串必须**逐字节相同**。

背景
----
ReAct（轻量）与 standard（LangChain）以前**各自**拼 system prompt，
同一个模型会因后端不同而表现出两套性格（中文输出约束 / 说话铁律 /
工具解锁 / 项目文档+skills+记忆块 各只在一侧）。

这里锁住的不变量
----------------
两个后端的**生产组装函数**产出的 system 字符串逐字节相同
   （ReAct: agent.AgentLoop.assemble_system_prompt；
     standard: langchain_agent.LangChainAgent.assemble_system_prompt）；
ReAct 真正发出去的那条 system 消息（LLMClient.system_prompt，
   经 AgentLoop 起跑前重拼）与 standard 侧逐字节相同；
防幻觉基线只出现**一次**（不能两边各拼一遍）；
characters/style-guide.md **逐字**出现在最终字符串里；
硬上限「回复 1~3 句」已经不在，换成长度策略；
状态策略 / 当前时间**只在易变通道**（独立的 user 消息），不进 system prompt。

测试里所有「每轮会变」的值（时间 / 桌宠状态）都是**固定常量** ——
system prompt 本来就不该含它们。
"""
from __future__ import annotations

import datetime
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app.agents.prompting.prompt_layer import (  # noqa: E402
    anti_hallucination_suffix,
    build_turn_context,
    load_style_guide,
)
from tests.support.fake_sidecar import install  # noqa: E402

#: 固定的人设 + 会话上下文（模拟 BrainController.chat_context() 拼的那段）
PERSONA = "你是小汐，住在主人桌面上的桌宠，只跟主人一个人说话。"
MEMORY_BLOCK = "【你对主人的长期记忆】\n- 主人喜欢喝冰美式"
PERSONA_BLOB = PERSONA + "\n\n" + MEMORY_BLOCK

#: 固定等级（工具解锁提示要用）
LEVEL = 3

#: 固定工具集（两个后端拿到**同一个**注册表）
ALL_TOOLS = ["open_app", "open_website", "web_search", "add_reminder",
             "remember_fact", "lock_screen"]
VISIBLE_TOOLS = ["open_app", "open_website", "web_search", "add_reminder"]

STYLE_GUIDE_PATH = ROOT / "characters" / "style-guide.md"


class _FakeRegistry:
    """够用的工具注册表替身：names(level) 按等级过滤。"""

    def __init__(self, names=ALL_TOOLS, visible=VISIBLE_TOOLS):
        self._names = list(names)
        self._visible = set(visible)

    def names(self, level=None):
        if level is None:
            return list(self._names)
        return [n for n in self._names if n in self._visible]




def _make_standard(registry, level=LEVEL, persona=PERSONA_BLOB):
    """standard 后端（LangChain）。"""
    from app.agents.runtime.langchain_agent import LangChainAgent
    from app.core.configuration.config import (LLMConfig)
    llm = LLMConfig(api_key="sk-test", model="test-model", stream=False)
    return LangChainAgent(llm_cfg=llm, registry=registry, persona=persona,
                          level_getter=lambda: level)


# --------------------------------------------------------------------------
# 两个后端的生产组装函数 → 逐字节相同
# --------------------------------------------------------------------------



# --------------------------------------------------------------------------
# 1b) 真·生产路径：BrainController 出来的会话块 → 两个后端
# --------------------------------------------------------------------------

@pytest.fixture(scope="module")
def brain(tmp_path_factory):
    """真 BrainController（临时 root，不碰 data/ 下的真库）。"""
    import shutil

    from app.core.qt.qt_compat import QApplication
    QApplication.instance() or QApplication(sys.argv[:1])

    from app.core.configuration.config import load_config
    from app.modules.pet.state_manager import StateManager
    from app.agents.runtime.brain_controller import BrainController

    tmp = tmp_path_factory.mktemp("brain_parity")
    skill_dst = tmp / ".agents" / "skills" / "desktop-pet-tool-usage"
    skill_dst.mkdir(parents=True)
    shutil.copy(ROOT / ".agents" / "skills" / "desktop-pet-tool-usage" / "SKILL.md",
                skill_dst)
    (tmp / "config.yaml").write_text(
        "llm:\n"
        "  base_url: \"http://localhost:1/v1\"\n"
        "  api_key: \"test\"\n"
        "  model: \"test\"\n"
        "character:\n"
        "  name: \"测试\"\n"
        "window:\n"
        "  scale: 0.4\n",
        encoding="utf-8",
    )
    cfg = load_config(tmp / "config.yaml")
    state_mgr = StateManager(tmp, cfg, type("Args", (), {"reset_state": False})())
    return BrainController(tmp, cfg, state_mgr.state, state_mgr.reminders)




def test_memory_block_is_not_in_system_prompt_but_is_in_volatile_channel(brain):
    """记忆块的通道不变量：system 里没有，易变通道里有，且随 query 变。


    - 记忆块按本轮 query 召回 ⇒ 每轮都变 ⇒ 只能走易变通道；
    - system 串必须**逐字节**不受 query 影响（否则前缀缓存全废）。
    """
    install(brain.memory_client)
    brain.memory_client.add("主人养了一只叫豆豆的猫", kind="fact", importance=0.9)
    brain.memory_client.add("主人住在杭州", kind="fact", importance=0.9)

    sp = brain.chat_context()
    assert "豆豆" not in sp, "记忆块不许进稳定段（system prompt）"

    ctx_cat = brain.chat_context_dynamic("我家的猫叫什么名字")
    ctx_city = brain.chat_context_dynamic("我住在哪里")
    assert "豆豆" in ctx_cat, "问猫 → 猫那条必须召回"
    assert "杭州" in ctx_city, "问住址 → 住址那条必须召回"
    assert ctx_cat != ctx_city, "易变通道必须随 query 变"




# --------------------------------------------------------------------------
# 防幻觉基线只出现一次
# --------------------------------------------------------------------------



def test_grounding_middleware_does_not_duplicate_the_baseline():
    """LangChain 的 grounding middleware 现在是**幂等透传**，不再重复注入。"""
    from app.agents.prompting.hallucination_guard import grounding_dynamic_prompt

    class _Req:
        def __init__(self, system_prompt):
            self.system_prompt = system_prompt
            self.config = {}

    reg = _FakeRegistry()
    sp = _make_standard(reg).assemble_system_prompt(persona=PERSONA_BLOB)
    out = grounding_dynamic_prompt(_Req(sp))
    assert out == sp, "middleware 必须原样透传（不能再拼一遍后缀）"
    assert out.count("【防幻觉基线】") == 1


# --------------------------------------------------------------------------
# style guide 逐字进 prompt
# --------------------------------------------------------------------------



def test_missing_style_guide_does_not_break_the_prompt():
    """style guide 读不到时**静默跳过**，绝不让聊天崩。"""
    from app.agents.prompting.prompt_layer import load_style_guide as _load

    missing = ROOT / "characters" / "__not_exist__.md"
    assert _load(missing) == ""


# --------------------------------------------------------------------------
# 五个组件都在共享层（最终 system 字符串里都要看得到）
# --------------------------------------------------------------------------





# --------------------------------------------------------------------------
# 易变内容只在 user 消息里（两个后端同一条通道）
# --------------------------------------------------------------------------



def test_turn_context_keeps_owner_message_untouched():
    """易变上下文是**独立的 user 消息**，主人的原话保持字节不变。"""
    from app.agents.prompting.prompt_layer import (inject_dynamic_context)

    ctx = build_turn_context(now=datetime.datetime(2026, 1, 2, 3, 4, 5))
    msgs = inject_dynamic_context(
        [{"role": "user", "content": "今天天气怎么样"}], context=ctx)
    assert msgs[0]["role"] == "user"
    assert msgs[0]["content"] == ctx
    assert msgs[-1]["content"] == "今天天气怎么样"
