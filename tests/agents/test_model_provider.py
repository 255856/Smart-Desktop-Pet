"""统一模型适配器：流式时序、取消、预算与一次性用量结算。"""
import asyncio
from types import SimpleNamespace

import pytest

from app.agents.runtime.events import RunContext
from app.agents.runtime.request_budget import RequestBudget
from app.core.configuration.config import LLMConfig


@pytest.mark.parametrize("stream", [True, False])
def test_provider_preserves_emotion_metadata_separately_from_text(monkeypatch, stream):
    from app.agents.llm import provider
    from langchain_core.messages import AIMessage, AIMessageChunk

    class Model:
        async def ainvoke(self, messages, config=None):
            return AIMessage(content="<think>不要显示</think>谢谢你 [love]")

        async def astream(self, messages):
            for part in ("<think>不要显示</think>谢谢你 [lo", "ve]"):
                yield AIMessageChunk(content=part)

    monkeypatch.setattr(provider, "create_model", lambda *a, **kw: Model())

    async def run():
        async with provider.LangChainModelProvider(LLMConfig(stream=stream)) as client:
            events = [e async for e in client.stream([])]
            assert events[-1].payload["text"] == "谢谢你"
            assert events[-1].payload["emotion"] == "shy"

    asyncio.run(run())


def test_closing_one_real_model_does_not_close_sibling_or_next_model():
    """使用真实 SDK 客户端，覆盖 LangChain 默认连接缓存导致的跨实例误关闭。"""
    from app.agents.llm.provider import create_model, close_model
    async def run():
        cfg = LLMConfig(api_key="fake", base_url="http://127.0.0.1:1/v1")
        first, second = create_model(cfg), create_model(cfg)
        try:
            assert first.root_async_client._client is not second.root_async_client._client
            assert first.root_client._client is not second.root_client._client
            await close_model(first)
            assert not second.root_async_client.is_closed()
            assert not second.root_client.is_closed()
            third = create_model(cfg)
            try:
                assert not third.root_async_client.is_closed()
                assert third.root_async_client._client is not first.root_async_client._client
            finally:
                await close_model(third)
        finally:
            await close_model(first)
            await close_model(second)
    asyncio.run(run())


def test_provider_stream_emits_before_completion_and_records_once(monkeypatch):
    from app.agents.llm import provider
    from langchain_core.messages import AIMessageChunk

    class Model:
        async def astream(self, messages):
            assert messages[-1].content == "你好"
            yield AIMessageChunk(content="你")
            yield AIMessageChunk(content="好", usage_metadata={"input_tokens": 4, "output_tokens": 2, "total_tokens": 6})

    monkeypatch.setattr(provider, "create_model", lambda *a, **kw: Model())
    records = []
    monkeypatch.setattr(provider, "record_usage", lambda *a, **kw: records.append((a, kw)))
    ctx = RunContext("one", "one", "t", RequestBudget())

    async def run():
        async with provider.LangChainModelProvider(LLMConfig()) as client:
            stream = client.stream([{"role": "user", "content": "你好"}], context=ctx)
            first = await anext(stream)
            assert first.kind == "text" and first.payload["text"] == "你"
            rest = [event async for event in stream]
            assert rest[-1].kind == "completed"
            assert rest[-1].payload["text"] == "你好"

    asyncio.run(run())
    assert ctx.budget.requests == 1
    assert ctx.budget.tokens == 6
    assert len(records) == 1


def test_provider_cancel_interrupts_pending_request(monkeypatch):
    from app.agents.llm import provider

    stopped = []

    class Model:
        async def ainvoke(self, messages, config=None):
            try:
                await asyncio.sleep(30)
            finally:
                stopped.append(True)

    monkeypatch.setattr(provider, "create_model", lambda *a, **kw: Model())

    async def run():
        cancel = asyncio.Event()
        async with provider.LangChainModelProvider(LLMConfig()) as client:
            task = asyncio.create_task(client.complete([], cancel_check=cancel.is_set))
            await asyncio.sleep(0.02)
            cancel.set()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, 1)

    asyncio.run(run())
    assert stopped == [True]


def test_nested_provider_does_not_leak_into_parent_graph_messages(monkeypatch):
    from typing import TypedDict
    from langchain_core.language_models.fake_chat_models import FakeListChatModel
    from langchain_core.messages import AIMessage
    from langgraph.graph import StateGraph, START, END
    from app.agents.llm import provider

    monkeypatch.setattr(provider, "create_model", lambda *a, **kw: FakeListChatModel(
        responses=["这是只供工具使用的内部看图说明"]))

    class State(TypedDict):
        messages: list

    async def run():
        async with provider.LangChainModelProvider(LLMConfig()) as client:
            async def tool_node(state):
                reply = await client.complete([{"role": "user", "content": "识图"}])
                assert "内部看图说明" in reply.text
                return {"messages": [AIMessage(content="画好了。") ]}

            graph = StateGraph(State)
            graph.add_node("tools", tool_node)
            graph.add_edge(START, "tools")
            graph.add_edge("tools", END)
            chunks = [m.content async for m, _ in graph.compile().astream(
                {"messages": []}, stream_mode="messages")]
            assert "".join(chunks) == "画好了。"
    asyncio.run(run())


def test_provider_does_not_retry_a_partially_emitted_stream(monkeypatch):
    from app.agents.llm import provider
    from langchain_core.messages import AIMessageChunk

    calls = []

    class Model:
        async def astream(self, messages):
            calls.append(1)
            yield AIMessageChunk(content="已收到")
            raise ConnectionError("断流")

    monkeypatch.setattr(provider, "create_model", lambda *a, **kw: Model())
    async def run():
        async with provider.LangChainModelProvider(LLMConfig()) as client:
            with pytest.raises(ConnectionError):
                async for _ in client.stream([]):
                    pass
    asyncio.run(run())
    assert len(calls) == 1


def test_provider_tools_preserve_multimodal_and_use_no_agent_loop(monkeypatch):
    from app.agents.llm import provider
    from langchain_core.messages import AIMessage

    class Model:
        def bind_tools(self, tools, **kwargs):
            assert tools == [{"type": "function"}]
            return self

        async def ainvoke(self, messages, config=None):
            assert messages[-1].content[0]["type"] == "image_url"
            return AIMessage(content="", tool_calls=[{"id": "call", "name": "ballot", "args": {"seat": 2}}])

    monkeypatch.setattr(provider, "create_model", lambda *a, **kw: Model())
    async def run():
        async with provider.LangChainModelProvider(LLMConfig()) as client:
            reply = await client.complete([{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:image/png;base64,YQ=="}}]}], tools=[{"type": "function"}])
            assert reply.tool_calls[0]["args"] == {"seat": 2}
    asyncio.run(run())


def test_provider_closes_owned_clients_on_error_and_close_is_idempotent(monkeypatch):
    from app.agents.llm import provider

    closed = []

    class AsyncClient:
        async def close(self):
            closed.append("async")

    class SyncClient:
        def close(self):
            closed.append("sync")

    class Model:
        root_async_client = AsyncClient()
        root_client = SyncClient()

        async def ainvoke(self, _messages, config=None):
            raise ValueError("无效响应")

    monkeypatch.setattr(provider, "create_model", lambda *a, **kw: Model())

    async def run():
        client = provider.LangChainModelProvider(LLMConfig())
        with pytest.raises(ValueError):
            async with client:
                await client.complete([])
        await client.aclose()

    asyncio.run(run())
    assert closed == ["async", "sync"]


def test_provider_retry_claims_shared_budget(monkeypatch):
    from app.agents.llm import provider
    from langchain_core.messages import AIMessage
    class Busy(Exception):
        status_code = 429
    calls = []
    class Model:
        async def ainvoke(self, messages, config=None):
            calls.append(1)
            if len(calls) < 3:
                raise Busy()
            return AIMessage(content="好了")
    monkeypatch.setattr(provider, "create_model", lambda *a, **kw: Model())
    original_sleep = asyncio.sleep
    async def no_delay(_seconds):
        await original_sleep(0)
    monkeypatch.setattr(provider.asyncio, "sleep", no_delay)
    ctx = RunContext("retry", "retry", "t", RequestBudget(max_requests=3))
    async def run():
        async with provider.LangChainModelProvider(LLMConfig()) as client:
            assert (await client.complete([], context=ctx)).text == "好了"
    asyncio.run(run())
    assert ctx.budget.requests == 3
    assert ctx.budget.reasons == ["model", "model_retry", "model_retry"]


def test_provider_sync_bridge_inherits_context_inside_running_loop(monkeypatch):
    from app.agents.llm import provider
    from langchain_core.messages import AIMessage
    class Model:
        async def ainvoke(self, messages, config=None):
            assert provider.current_run_context.get().root_run_id == "root"
            return AIMessage(content="识图结果")
    monkeypatch.setattr(provider, "create_model", lambda *a, **kw: Model())
    ctx = RunContext("root", "root", "t", RequestBudget())
    async def run():
        token = provider.current_run_context.set(ctx)
        try:
            assert provider.complete_sync(LLMConfig(), []).text == "识图结果"
        finally:
            provider.current_run_context.reset(token)
    asyncio.run(run())
    assert ctx.budget.requests == 1


def test_provider_nonstream_and_chunked_thoughts(monkeypatch):
    from app.agents.llm import provider
    from langchain_core.messages import AIMessage, AIMessageChunk
    class Model:
        async def ainvoke(self, messages, config=None):
            return AIMessage(content="<think>秘密</think>你好")
        async def astream(self, messages):
            for text in ("<thi", "nk>秘密</thi", "nk>你", "好"):
                yield AIMessageChunk(content=text)
    monkeypatch.setattr(provider, "create_model", lambda *a, **kw: Model())
    async def run(stream):
        async with provider.LangChainModelProvider(LLMConfig(stream=stream)) as client:
            events = [ev async for ev in client.stream([])]
            assert "".join(ev.payload["text"] for ev in events if ev.kind == "text") == "你好"
            assert events[-1].payload["text"] == "你好"
    asyncio.run(run(True))
    asyncio.run(run(False))
