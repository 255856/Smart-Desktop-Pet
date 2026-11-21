"""Offline regressions for the measured Agent bottlenecks."""
import asyncio
import json
from types import SimpleNamespace as NS
from unittest.mock import patch

import pytest

from app.agents.prompting.intent import (_pending_actions)
from app.agents.tools import ToolRegistry, Tool
from app.agents.tools._core import ToolResult


def make_registry(fn=lambda app_name: "合成操作成功"):
    reg = ToolRegistry()
    reg.register(Tool("open_app", "synthetic", {
        "type": "object", "properties": {"app_name": {"type": "string"}},
        "required": ["app_name"], "additionalProperties": False,
    }, fn))
    return reg


def call(name, ident):
    return dict(id=ident, name="open_app", arguments=json.dumps({"app_name": name}))




@pytest.mark.parametrize("second", [ToolResult("error", "错误：失败"), ToolResult("denied", "拒绝")])
def test_failures_and_duplicate_arguments_do_not_complete_targets(second):
    query = "打开应用甲，并打开应用乙"
    ok = ToolResult("ok", "成功")
    used = [("open_app", '{"app_name":"应用甲"}', ok)]
    assert _pending_actions(query, used + used) == ["打开应用乙"]
    assert _pending_actions(query, used + [("open_app", '{"app_name":"应用乙"}', second)]) == ["打开应用乙"]
    assert _pending_actions(query, used + [("open_app", '{"app_name":"应用丙"}', ok)]) == ["打开应用乙"]




def test_real_saver_retention_resume_and_prune(tmp_path):
    from app.agents.runtime.langchain_agent import LangChainAgent
    from app.agents.runtime.checkpoint_maintenance import retain_checkpoints
    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
    from langgraph.graph import START, END, StateGraph, MessagesState
    from langchain_core.messages import AIMessage, HumanMessage

    async def run():
        async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "c.db")) as saver:
            async def node(state):
                return {"messages": [AIMessage(content="合成回复")]}

            builder = StateGraph(MessagesState)
            builder.add_node("model", node)
            builder.add_edge(START, "model")
            builder.add_edge("model", END)
            graph = builder.compile(checkpointer=saver)
            cfg = {"configurable": {"thread_id": "ours"}}
            other = {"configurable": {"thread_id": "other"}}
            await graph.ainvoke({"messages": [HumanMessage(content="另一会话")]}, other)
            for i in range(12):
                await graph.ainvoke({"messages": LangChainAgent._checkpoint_input(
                    [HumanMessage(content=f"问题{i}")])}, cfg)
                await retain_checkpoints(saver, "ours", keep=4, max_bytes=100000)
            async with saver.conn.execute("SELECT COUNT(*) FROM checkpoints WHERE thread_id='ours'") as cur:
                assert (await cur.fetchone())[0] <= 4
            async with saver.conn.execute(
                    "SELECT COUNT(*) FROM writes w WHERE thread_id='ours' AND NOT EXISTS "
                    "(SELECT 1 FROM checkpoints c WHERE c.thread_id=w.thread_id AND "
                    "c.checkpoint_ns=w.checkpoint_ns AND c.checkpoint_id=w.checkpoint_id)") as cur:
                assert (await cur.fetchone())[0] == 0
            assert await saver.aget_tuple(other) is not None
            await graph.ainvoke({"messages": [HumanMessage(content="继续")]}, cfg)
            assert "继续" in str((await graph.aget_state(cfg)).values)
            fake = NS(_checkpointer=saver, thread_id="ours")
            await LangChainAgent._prune_bloated_checkpoint(fake, max_bytes=1)
            assert await saver.aget_tuple(cfg) is None
            assert await saver.aget_tuple(other) is not None

    asyncio.run(run())


def test_checkpoint_maintenance_preserves_interrupt_and_resume(tmp_path):
    from app.agents.runtime.checkpoint_maintenance import retain_checkpoints
    from app.agents.runtime.langchain_agent import LangChainAgent
    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
    from langgraph.graph import START, END, StateGraph, MessagesState
    from langgraph.types import interrupt, Command
    from langchain_core.messages import HumanMessage, AIMessage

    async def run():
        async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "interrupt.db")) as saver:
            def confirm(state, config):
                # Python 3.10 requires explicit runnable context propagation.
                from langchain_core.runnables.config import var_child_runnable_config
                token = var_child_runnable_config.set(config)
                try:
                    answer = interrupt("confirm")
                    return {"messages": [AIMessage(content=str(answer))]}
                finally:
                    var_child_runnable_config.reset(token)

            builder = StateGraph(MessagesState)
            builder.add_node("confirm", confirm)
            builder.add_edge(START, "confirm")
            builder.add_edge("confirm", END)
            graph = builder.compile(checkpointer=saver)
            cfg = {"configurable": {"thread_id": "ours"}}
            await graph.ainvoke({"messages": [HumanMessage(content="确认测试")]}, cfg)
            await retain_checkpoints(saver, "ours", keep=1, max_bytes=1)
            await LangChainAgent._prune_bloated_checkpoint(
                NS(_checkpointer=saver, thread_id="ours"), max_bytes=1)
            assert await saver.aget_tuple(cfg) is not None
            result = await graph.ainvoke(Command(resume="confirmed"), cfg)
            assert result["messages"][-1].content == "confirmed"

    asyncio.run(run())


def test_plan_replaces_history_and_retains_bounded_real_checkpoints(tmp_path):
    from app.agents.runtime.langchain_agent import LangChainAgent, LangChainAgentConfig
    from app.core.configuration.config import (LLMConfig)
    from app.agents.runtime.request_budget import current_request_budget
    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
    from langgraph.graph import START, END, StateGraph, MessagesState
    from langchain_core.messages import AIMessage

    async def run():
        async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "plan.db")) as saver:
            async def node(state):
                return {"messages": [AIMessage(content="合成计划")]}

            builder = StateGraph(MessagesState)
            builder.add_node("model", node)
            builder.add_edge(START, "model")
            builder.add_edge("model", END)
            agent = LangChainAgent(LLMConfig(), ToolRegistry(), thread_id="plan-test",
                                   cfg=LangChainAgentConfig(checkpoint_keep=4))
            agent._agent = builder.compile(checkpointer=saver)
            agent._checkpointer = saver

            async def ensure():
                assert current_request_budget.get() is not None

            agent._ensure_agent = ensure
            for i in range(8):
                events = [ev async for ev in agent.plan([
                    {"role": "user", "content": "旧问题"},
                    {"role": "assistant", "content": "旧回答"},
                    {"role": "user", "content": f"新计划{i}"},
                ])]
                assert events[-1][0] == "done"
                assert current_request_budget.get() is None
            state = await agent._agent.aget_state({"configurable": {"thread_id": agent.thread_id}})
            assert len(state.values["messages"]) == 4
            assert state.values["messages"][-2].content.startswith("新计划7")
            async with saver.conn.execute("SELECT COUNT(*) FROM checkpoints") as cur:
                assert (await cur.fetchone())[0] == 4

    asyncio.run(run())


def test_plan_and_run_serialize_and_close_before_retention(monkeypatch):
    from app.agents.runtime.langchain_agent import LangChainAgent, LangChainAgentConfig
    from app.core.configuration.config import (LLMConfig)
    from app.agents.runtime.request_budget import current_request_budget

    async def run():
        agent = LangChainAgent(LLMConfig(), ToolRegistry(), cfg=LangChainAgentConfig())
        agent._checkpointer = NS(conn=True)
        active = []
        budgets = []
        maintenance = []

        async def operation(messages, cancel_check=None):
            assert active == []
            active.append(messages)
            budgets.append(current_request_budget.get())
            try:
                await asyncio.sleep(0)
                yield ("text", "合成结果")
            finally:
                active.clear()

        async def retain(*args, **kwargs):
            assert active == []
            assert current_request_budget.get() is None
            maintenance.append(True)

        agent._run = agent._plan = operation
        monkeypatch.setattr("app.agents.runtime.checkpoint_maintenance.retain_checkpoints", retain)

        async def consume(stream):
            async for _ in stream:
                pass

        await asyncio.gather(consume(agent.run([])), consume(agent.plan([])))
        # Early close must close the operation before maintenance and unlock.
        stream = agent.plan([])
        await stream.__anext__()
        await stream.aclose()
        assert len(maintenance) == 3
        assert all(budget is not None for budget in budgets)
        assert len({id(budget) for budget in budgets}) == 3
        assert current_request_budget.get() is None
        assert not agent._run_lock.locked()

    asyncio.run(run())


def test_plan_early_close_stops_graph_before_checkpoint_maintenance(monkeypatch):
    from app.agents.runtime.langchain_agent import LangChainAgent
    from app.core.configuration.config import (LLMConfig)
    from langchain_core.messages import AIMessageChunk
    closed = []

    class Graph:
        async def astream(self, *args, **kwargs):
            try:
                yield AIMessageChunk(content="合成计划"), {}
                await asyncio.Event().wait()
            finally:
                closed.append(True)

    async def ensure():
        pass

    async def retain(*args, **kwargs):
        assert closed == [True]

    async def run():
        agent = LangChainAgent(LLMConfig(), ToolRegistry())
        agent._ensure_agent = ensure
        agent._agent = Graph()
        agent._checkpointer = NS(conn=True)
        monkeypatch.setattr("app.agents.runtime.checkpoint_maintenance.retain_checkpoints", retain)
        stream = agent.plan([{"role": "user", "content": "规划"}])
        assert (await stream.__anext__())[0] == "text"
        await stream.aclose()
        assert closed == [True]

    asyncio.run(run())




def test_standard_model_calls_use_shared_budget_and_retry_transient_errors():
    from app.agents.runtime.request_budget import (RequestBudget, RequestBudgetExceeded,
                                         current_request_budget, model_budget_middleware)
    from langchain.agents.middleware.types import ModelResponse, ModelRequest
    from langchain_core.messages import AIMessage

    class TransientError(Exception):
        status_code = 429

    attempts = []

    async def handler(request):
        attempts.append(True)
        if len(attempts) == 1:
            raise TransientError()
        return ModelResponse(result=[AIMessage(content="合成回复", usage_metadata={
            "input_tokens": 2, "output_tokens": 3, "total_tokens": 5})])

    async def run():
        budget = RequestBudget(max_requests=2)
        token = current_request_budget.set(budget)
        try:
            middleware = model_budget_middleware()
            request = ModelRequest(model=None, messages=[], state={}, runtime=None)
            with patch("asyncio.sleep", return_value=None):
                result = await middleware.awrap_model_call(request, handler)
            assert result.result[0].content == "合成回复"
            assert budget.requests == 2 and budget.tokens == 5
            with pytest.raises(RequestBudgetExceeded):
                await middleware.awrap_model_call(request, handler)
        finally:
            current_request_budget.reset(token)

    asyncio.run(run())


def test_converted_tools_recheck_execution_allowlist():
    from app.agents.runtime.langchain_agent import convert_tools
    reg = make_registry()
    converted = convert_tools(reg)[0]
    with patch.object(reg, "_allowlist_allows", return_value=(False, "not_allowed")):
        assert "白名单" in converted.invoke({"app_name": "应用甲"})


def test_standard_graph_enforces_budget_on_python310():
    from app.agents.runtime.request_budget import (RequestBudget, RequestBudgetExceeded,
                                         current_request_budget, model_budget_middleware)
    from langchain.agents import create_agent
    from langchain_core.language_models.chat_models import BaseChatModel
    from langchain_core.outputs import ChatResult, ChatGeneration
    from langchain_core.messages import AIMessage

    class Model(BaseChatModel):
        @property
        def _llm_type(self):
            return "offline"

        def _generate(self, messages, **kwargs):
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content="你好"))])

    async def run():
        graph = create_agent(Model(), tools=[], middleware=[model_budget_middleware()])
        token = current_request_budget.set(RequestBudget(max_requests=0))
        try:
            with pytest.raises(RequestBudgetExceeded):
                await graph.ainvoke({"messages": [{"role": "user", "content": "你好"}]})
        finally:
            current_request_budget.reset(token)

    asyncio.run(run())










@pytest.mark.parametrize("value", [-1, "2", True])
def test_backends_reject_same_raw_invalid_values(value):
    from app.agents.runtime.langchain_agent import convert_tools
    calls = []
    reg = ToolRegistry()
    reg.register(Tool("bounded", "synthetic", {
        "type": "object", "properties": {"value": {"type": "integer", "minimum": 0}},
        "required": ["value"], "additionalProperties": False,
    }, lambda value: calls.append(value) or "成功"))
    assert reg.execute("bounded", {"value": value}).error_code == "bad_args"
    assert convert_tools(reg)[0].invoke({"value": value}).startswith(("失败：", "错误："))
    assert not calls


def test_long_stream_has_bounded_full_scans_and_preserves_final_text():
    from app.ui.chat_window import ChatWindow
    from app.agents.llm.response import (sanitize_text)
    text = "这是一段中文说明。" * 1800
    window = NS(llm_cfg=NS(stream=True), _current_bot_msg=NS(content=""), _streaming_raw="", _san_len=0, _SAN_STEP=32,
                _streaming_san="", trace=None, _note_turn_progress=lambda: None,
                _reply_source_texts=lambda: (), _streaming_shows_live=lambda: True,
                _refresh_streaming_message=lambda: None, streaming_chunk=NS(emit=lambda t: None),
                _tts_drain_sentences=lambda t: None)
    with patch("app.agents.llm.response.sanitize_text", wraps=sanitize_text) as clean, patch(
            "app.ui.chat_window.time.monotonic", return_value=1):
        for index in range(0, len(text), 2):
            ChatWindow._on_chunk(window, text[index:index + 2])
        assert clean.call_count < 90
    assert window._streaming_raw == text
    assert window._streaming_san == sanitize_text(text[:window._san_len])


def test_long_stream_timed_update_keeps_small_network_chunks_visible():
    from app.ui.chat_window import ChatWindow
    window = NS(llm_cfg=NS(stream=True), _current_bot_msg=NS(content=""), _streaming_raw="中文说明。" * 1800,
                _san_len=9000, _SAN_STEP=32, _san_updated_at=1.0,
                _streaming_san="旧文本", trace=None, _note_turn_progress=lambda: None,
                _reply_source_texts=lambda: (), _streaming_shows_live=lambda: True,
                _refresh_streaming_message=lambda: None, streaming_chunk=NS(emit=lambda t: None),
                _tts_drain_sentences=lambda t: None)
    with patch("app.ui.chat_window.time.monotonic", return_value=1.2):
        ChatWindow._on_chunk(window, "新的中文句子。" * 5)
    assert "新的中文句子" in window._streaming_san
