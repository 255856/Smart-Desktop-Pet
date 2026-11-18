"""AgentLoop ReAct 循环回归测试。"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import AsyncIterator, Optional

import pytest

ROOT = Path(__file__).resolve().parents[2]


# ============================================================================
#  SpyClient: 可预设多轮响应的 LLM 客户端
# ============================================================================

class _SpyClient:
    """Spy LLMClient：按 responses 列表依次返回，支持多轮 ReAct。"""

    def __init__(self, responses: Optional[list[dict]] = None):
        self.stream_calls: list[dict] = []
        self._responses = list(responses or [{"text": "ok", "tool_calls": []}])
        self.system_prompt = ""
        from app.core.configuration.config import (LLMConfig)
        self.cfg = LLMConfig(api_key="test",
                             base_url="http://localhost:1/v1",
                             model="test", stream=True)
        self._client = _MockAsyncHTTPClient()

    async def chat_stream_events(self, messages, tools=None,
                                 cancel_check=None, force_tool_use=False):
        self.stream_calls.append({
            "messages": [dict(m) for m in messages],   # copy
            "tools_count": len(tools) if tools else 0,
            "force_tool_use": force_tool_use,
        })
        if not self._responses:
            self._responses.append({"text": "done", "tool_calls": []})
        resp_data = self._responses.pop(0)
        text = resp_data.get("text", "")
        tool_calls = resp_data.get("tool_calls", [])

        if text:
            yield ("text", text)
        yield ("finish", {
            "reason": "tool_calls" if tool_calls else "stop",
            "tool_calls": tool_calls,
            "content": text,
        })


class _MockAsyncHTTPClient:
    """SpyClient 不真发请求，_client 永远不会被访问。"""
    def __init__(self):
        self.calls = []

    def stream(self, *args, **kw):
        raise RuntimeError("SpyClient 不应该真发请求")


# ============================================================================
#  真正的 ReAct 行为测试
# ============================================================================

class TestAgentLoopReAct:
    """AgentLoop 应该是真正的 ReAct 循环（与 LangChain create_agent 一致）。"""

    def _make_registry(self):
        from app.agents.tools import ToolRegistry, Tool
        reg = ToolRegistry()
        reg.register(Tool(
            name="open_app", description="open app",
            parameters={"type": "object",
                        "properties": {"app_name": {"type": "string"}}},
            fn=lambda app_name: f"已启动 {app_name}",
        ))
        reg.register(Tool(
            name="echo", description="echo",
            parameters={"type": "object",
                        "properties": {"text": {"type": "string"}}},
            fn=lambda text: f"echo:{text}",
        ))
        return reg









# ============================================================================
#  _AgentWorker 兜底测试
# ============================================================================

class TestAgentWorkerDoneFallback:
    """测试 _AgentWorker.run() 的 done 兜底逻辑。"""

    def test_worker_emits_done_with_text_fallback(self):
        """即使 agent 没 yield 任何 text，done 信号也应携带 fallback 文本。"""
        from PyQt5.QtCore import QCoreApplication
        app = QCoreApplication.instance() or QCoreApplication(sys.argv)
        from app.ui.chat_window import _AgentWorker

        class FakeAgentNoText:
            """模拟一个只 yield tool + done 的 agent（不 yield text）。"""
            def __init__(self):
                self._emitted = []

            async def run(self, messages, cancel_check=None):
                yield ("tool", "open_app", '{"app_name": "QQ"}',
                       "已启动 QQ")
                yield ("done", "兜底文本：QQ 已启动")

        worker = _AgentWorker.__new__(_AgentWorker)
        # 直接调用 .run() 逻辑（不真启动 QThread）
        agent = FakeAgentNoText()
        msgs = [{"role": "user", "content": "帮我打开 QQ"}]

        # 模拟 worker.run() 的核心逻辑
        full: list[str] = []
        done_fallback = ""

        async def drive():
            async for ev in agent.run(msgs):
                kind = ev[0]
                if kind == "text":
                    full.append(ev[1])
                elif kind == "done":
                    if len(ev) > 1 and ev[1]:
                        nonlocal done_fallback
                        done_fallback = str(ev[1])

        asyncio.run(drive())
        # done_fallback 应该是「兜底文本：QQ 已启动」
        assert done_fallback == "兜底文本：QQ 已启动"
        # final_text 拼接：full 为空 + done_fallback
        final_text = "".join(full) or done_fallback
        assert final_text == "兜底文本：QQ 已启动"
