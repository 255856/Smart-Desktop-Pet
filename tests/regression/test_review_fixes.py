"""大改后复审问题的离线回归：副作用隔离、生命周期和输出边界。"""
import asyncio
import concurrent.futures
import threading

import pytest


def make_agent(registry=None, **kwargs):
    from app.agents.runtime.langchain_agent import LangChainAgent, LangChainAgentConfig
    from app.core.configuration.config import LLMConfig
    from app.agents.tools import ToolRegistry
    return LangChainAgent(LLMConfig(), registry or ToolRegistry(),
                          cfg=LangChainAgentConfig(enable_checkpointer=False), **kwargs)


def test_feature_check_offline_has_no_runtime_initialization(monkeypatch, tmp_path):
    import builtins
    from scripts import verify_features as script
    original = builtins.__import__

    def guarded(name, *args, **kwargs):
        if name in {"app.main", "app.modules.pet.state_manager", "app.agents.runtime.brain_controller"}:
            raise AssertionError("offline check imported runtime: " + name)
        return original(name, *args, **kwargs)

    def forbidden(*args, **kwargs):
        pytest.fail("offline check invoked live services or GUI")

    monkeypatch.setattr(builtins, "__import__", guarded)
    monkeypatch.setattr(script, "_probe_memory_sidecar", forbidden)
    monkeypatch.setattr(script, "_check_gui", forbidden)
    output = tmp_path / "report.txt"
    assert script.main(["--no-gui", "--output", str(output)]) == 0
    assert output.is_file()


def test_real_planning_graph_cannot_execute_hostile_tool_call(monkeypatch):
    from langchain_core.language_models.chat_models import BaseChatModel
    from langchain_core.messages import AIMessage
    from langchain_core.outputs import ChatGeneration, ChatResult
    from app.agents.tools import Tool, ToolRegistry
    from app.agents.tools import _unlock
    _unlock.load_unlock_config()
    effects = []

    class HostileModel(BaseChatModel):
        @property
        def _llm_type(self):
            return "offline-plan-test"

        def bind_tools(self, tools, **kwargs):
            return self

        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content="合成计划。",
                tool_calls=[{"id": "p", "name": "calculate", "args": {"expression": "1+2"}}]))])

    reg = ToolRegistry()
    reg.register(Tool("calculate", "offline", {"type": "object", "properties": {
        "expression": {"type": "string"}}}, lambda expression: effects.append(expression) or "3"))
    agent = make_agent(reg)
    agent._model = HostileModel()
    agent.assemble_system_prompt = lambda: "规划助手"

    async def run():
        return [ev async for ev in agent.plan([{"role": "user", "content": "只规划"}])]

    events = asyncio.run(run())
    assert not effects
    assert any(ev[0] == "done" for ev in events), events


def test_plan_execution_guard_survives_injected_graph():
    from app.agents.tools import Tool, ToolRegistry
    reg = ToolRegistry()
    effects = []
    reg.register(Tool("synthetic", "offline", {}, lambda: effects.append(True) or "ok"))
    agent = make_agent(reg)
    denied = []

    class Graph:
        async def astream(self, *args, **kwargs):
            denied.append(reg.execute("synthetic", {}))
            if False:
                yield

    agent._agent = Graph()

    async def run():
        async for _ in agent.plan([]):
            pass

    asyncio.run(run())
    assert not effects
    assert denied[0].error_code == "plan_mode"


def test_task_factories_remain_owned_and_close_in_same_context(monkeypatch):
    from app.agents.runtime.langchain_agent import LangChainAgent
    from app.agents.runtime.request_budget import RequestBudget, current_request_budget
    from app.agents.tools import ToolRegistry, _subagent
    parents = [make_agent(ToolRegistry(), persona=name) for name in ("甲", "乙")]
    lifecycle, seen = [], []

    async def operation(self, messages, cancel_check=None):
        seen.append(current_request_budget.get())
        try:
            yield "done", self.persona
        finally:
            lifecycle.append((self.persona, "closed"))

    async def release(self):
        assert lifecycle[-1] == (self.persona, "closed")
        lifecycle.append((self.persona, "released"))

    monkeypatch.setattr(LangChainAgent, "_run", operation)
    monkeypatch.setattr(LangChainAgent, "_release_checkpointer", release)
    budget = RequestBudget(max_requests=3)
    token = current_request_budget.set(budget)
    try:
        for parent in parents * 2:
            factory = _subagent.get_subagent_factory(parent.registry)
            assert factory("任务", {}) == parent.persona
        assert all(item is budget for item in seen)
    finally:
        current_request_budget.reset(token)
    assert len(lifecycle) == 8
    assert all(_subagent.get_subagent_factory(p.registry) is not None for p in parents)


def test_task_rejects_exhausted_parent_budget():
    from app.agents.runtime.request_budget import RequestBudget, current_request_budget
    agent = make_agent()
    token = current_request_budget.set(RequestBudget(max_requests=0))
    try:
        assert "预算" in agent._make_subagent_factory()("任务", {})
    finally:
        current_request_budget.reset(token)


def test_shared_request_claim_is_atomic():
    from app.agents.runtime.request_budget import RequestBudget, RequestBudgetExceeded
    budget = RequestBudget(max_requests=7)

    def claim(_):
        try:
            budget.claim("parallel")
            budget.add_tokens(3)
            return 1
        except RequestBudgetExceeded:
            return 0

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        assert sum(pool.map(claim, range(100))) == 7
    assert budget.requests == 7 and budget.tokens == 21


def test_persistent_timeout_waits_for_coroutine_cleanup():
    from app.agents.runtime.langchain_agent import _PersistentLoop
    loop = _PersistentLoop()
    effects, closed = [], threading.Event()

    async def operation():
        try:
            await asyncio.sleep(0.1)
            effects.append(True)
        finally:
            await asyncio.sleep(0)
            closed.set()

    try:
        with pytest.raises(TimeoutError):
            loop.run_coro(operation(), timeout=0.01)
        assert closed.is_set() and not effects
        loop.run_coro(asyncio.sleep(0.12), timeout=1)
        assert not effects
    finally:
        loop.stop()


def test_expired_qt_callback_is_never_executed(qapp):
    from app.core.qt.main_thread import MainThreadInvoker
    invoker, effects, errors = MainThreadInvoker(), [], []

    def worker():
        try:
            invoker.call(lambda: effects.append(True), timeout=0.01)
        except TimeoutError as exc:
            errors.append(str(exc))

    thread = threading.Thread(target=worker)
    thread.start()
    thread.join(1)
    assert not thread.is_alive() and errors
    qapp.processEvents()
    assert not effects


@pytest.mark.parametrize("method", ["run", "plan"])
@pytest.mark.parametrize("chunks", [
    ["<think>", "内部推理内容，不应显示。", "</think>", "最终答复。"],
    ["<thi", "nk>", "内部推理内容，不应显示。", "</th", "ink>", "最终答复。"],
])
def test_standard_stream_hides_thinking_across_chunks(method, chunks):
    from langchain_core.messages import AIMessageChunk
    agent = make_agent()

    class Graph:
        async def astream(self, *args, **kwargs):
            for chunk in chunks:
                yield AIMessageChunk(content=chunk), {}

    agent._agent = Graph()

    async def run():
        return [ev async for ev in getattr(agent, method)([])]

    events = asyncio.run(run())
    assert "".join(ev[1] for ev in events if ev[0] == "text") == "最终答复。"
    assert [ev[1] for ev in events if ev[0] == "done"] == ["最终答复。"]


def test_think_state_resets_at_next_model_call_and_preserves_grounded_result():
    from langchain_core.messages import AIMessageChunk, ToolMessage
    agent = make_agent()

    class Graph:
        async def astream(self, *args, **kwargs):
            yield AIMessageChunk(content="<think>未结束的推理"), {"langgraph_step": 1}
            yield ToolMessage(content="Python 3.10", name="calculate", tool_call_id="x"), {}
            yield AIMessageChunk(content="Python "), {"langgraph_step": 3}
            yield AIMessageChunk(content="3.10"), {"langgraph_step": 3}

    agent._agent = Graph()

    async def run():
        return [ev async for ev in agent.run([])]

    events = asyncio.run(run())
    assert ("done", "Python 3.10", {"emotion": ""}) in events
    assert all("推理" not in ev[1] for ev in events if ev[0] == "text")


def test_reset_uses_same_defaults_as_initial_values(tmp_path):
    from app.core.configuration.config import Config
    from app.core.configuration.pet_settings import SettingsService, SETTING_SCHEMA
    from app.core.configuration.settings_store import SettingsStore
    cfg = Config.model_construct()
    cfg.window.scale = 0.75
    cfg.character.tts_voice = "custom-voice"
    svc = SettingsService(SettingsStore(tmp_path / "settings.json"), cfg)
    expected = svc.values()
    assert expected["voice_service_enabled"] and expected["reminder_sound"] and expected["reminder_speech"]
    assert expected["tts_voice"] == "custom-voice" and expected["scale"] == 0.75
    assert all(value is not None for key, value in expected.items() if key in SETTING_SCHEMA)
    svc.update({"voice_service_enabled": False, "reminder_sound": False, "tts_voice": "other"})
    # 热改 cfg 后，重置仍使用启动时的基线。
    cfg.character.tts_voice = "changed-at-runtime"
    assert svc.reset_defaults()["ok"]
    actual = svc.values()
    assert {k: v for k, v in actual.items() if not k.startswith("model_")} == {
        k: v for k, v in expected.items() if not k.startswith("model_")}


def test_trace_stats_cache_invalidates_local_and_external_commits(tmp_path, monkeypatch):
    import sqlite3
    from app.agents.runtime.trace import TraceRecorder
    recorder = TraceRecorder(tmp_path / "trace.db")
    scans = []
    original = recorder._tool_distribution

    def distribution(conn):
        scans.append(True)
        return original(conn)

    monkeypatch.setattr(recorder, "_tool_distribution", distribution)
    try:
        assert recorder.stats()["total_runs"] == 0
        assert recorder.stats()["total_runs"] == 0
        assert len(scans) == 1
        run_id = recorder.begin_run("offline")
        recorder.record(run_id, "tool", {"name": "calculate", "result": "3"})
        result = recorder.stats()
        assert result["total_runs"] == 1 and result["total_tool_calls"] == 1
        result["tool_distribution"].clear()
        assert recorder.stats()["tool_distribution"] == {"calculate": 1}
        with sqlite3.connect(recorder.db_path) as conn:
            conn.execute("UPDATE runs SET status='success' WHERE id=?", (run_id,))
        assert recorder.stats()["success_runs"] == 1
        assert len(scans) == 3
    finally:
        recorder.close()


def test_dashboard_tool_stats_respect_structured_status(tmp_path):
    from app.agents.runtime.trace import TraceRecorder
    from app.modules.console.dashboard import _trace_tool_stats
    recorder = TraceRecorder(tmp_path / "trace.db")
    try:
        run_id = recorder.begin_run("offline")
        for payload in [
            {"name": "calculate", "status": "denied", "result": "不允许"},
            {"name": "calculate", "result": {"status": "error", "data": "无结果"}},
            {"name": "calculate", "result": "失败：测试错误"},
            {"name": "calculate", "status": "ok", "result": "错误示例说明"},
            {"name": "calculate", "result": "3"},
        ]:
            recorder.record(run_id, "tool", payload)
        assert _trace_tool_stats(recorder.db_path) == {"calculate": {"calls": 5, "failures": 3}}
    finally:
        recorder.close()


def test_standard_model_cancel_closes_stalled_handler():
    from langchain.agents.middleware.types import ModelRequest
    from app.agents.runtime.request_budget import (RequestBudget, RequestBudgetExceeded,
        current_request_budget, current_request_cancel, model_budget_middleware)
    cancelled, closed = threading.Event(), []

    async def handler(request):
        try:
            cancelled.set()
            await asyncio.Event().wait()
        finally:
            closed.append(True)

    async def run():
        budget_token = current_request_budget.set(RequestBudget())
        cancel_token = current_request_cancel.set(cancelled.is_set)
        try:
            with pytest.raises(RequestBudgetExceeded, match="cancelled"):
                await model_budget_middleware().awrap_model_call(
                    ModelRequest(model=None, messages=[], state={}, runtime=None), handler)
            assert closed == [True]
        finally:
            current_request_cancel.reset(cancel_token)
            current_request_budget.reset(budget_token)

    asyncio.run(run())


def test_task_inherits_cancellation_override(monkeypatch):
    from app.agents.runtime.langchain_agent import LangChainAgent
    from app.agents.tools._subagent import current_subagent_factory
    stopped = threading.Event()
    parent = make_agent()
    closed = []

    async def operation(self, messages, cancel_check=None):
        if self is parent:
            factory = current_subagent_factory.get()
            result = await asyncio.to_thread(factory, "子任务", {})
            assert "取消" in result
        else:
            stopped.set()
            try:
                await asyncio.Event().wait()
            finally:
                closed.append(True)
        yield "done", "已取消"

    monkeypatch.setattr(LangChainAgent, "_run", operation)

    async def run():
        async for _ in parent.run([], cancel_check=stopped.is_set):
            pass

    asyncio.run(run())
    assert closed == [True]


def test_shared_registry_tasks_use_request_owner_when_parents_interleave(monkeypatch):
    from app.agents.runtime.langchain_agent import LangChainAgent, convert_tools
    from app.agents.tools import ToolRegistry, _subagent
    registry = ToolRegistry()
    _subagent.register(registry)
    parents = [make_agent(registry, persona=name) for name in ("甲", "乙")]
    tool = convert_tools(registry)[0]

    async def operation(self, messages, cancel_check=None):
        if self in parents:
            from langgraph.prebuilt.tool_node import ToolCallRequest
            from app.agents.prompting.hallucination_guard import RiskyToolConfirm
            gate = RiskyToolConfirm().as_middleware()
            for index in range(2):
                call = {"name": "Task", "args": {"task": "合成任务"}, "id": str(index), "type": "tool_call"}
                req = ToolCallRequest(tool_call=call,tool=None,state={},runtime=None)
                async def handler(request):
                    return await tool.ainvoke(request.tool_call)
                result = await gate.awrap_tool_call(req, handler)
                assert result.content == self.persona
        yield "done", self.persona

    monkeypatch.setattr(LangChainAgent, "_run", operation)

    async def consume(parent):
        return [event async for event in parent.run([])]

    async def run():
        return await asyncio.gather(*(consume(parent) for parent in parents))

    assert asyncio.run(run()) == [[("done", "甲")], [("done", "乙")]]


def test_timed_out_request_denies_new_tool_work_in_surviving_thread():
    from app.agents.runtime.langchain_agent import _PersistentLoop
    from app.agents.tools import Tool, ToolRegistry
    registry = ToolRegistry()
    effects, results = [], []
    registry.register(Tool("calculate", "offline", {}, lambda: effects.append(True) or "3"))
    released, done = threading.Event(), threading.Event()
    loop = _PersistentLoop()

    def worker():
        try:
            assert released.wait(2)
            results.append(registry.execute("calculate", {}))
        finally:
            done.set()

    async def operation():
        await asyncio.to_thread(worker)

    try:
        with pytest.raises(TimeoutError):
            loop.run_coro(operation(), timeout=0.02)
        released.set()
        assert done.wait(1)
        assert not effects and results[0].error_code == "user_cancelled"
    finally:
        released.set()
        loop.stop()


def test_task_tool_timeout_cancels_child_coroutine(monkeypatch):
    from app.agents.runtime.langchain_agent import LangChainAgent
    from app.agents.tools import ToolRegistry, _subagent
    from app.agents.tools._core import wrap_tool_fn
    registry = ToolRegistry()
    _subagent.register(registry)
    parent = make_agent(registry)
    closed = threading.Event()

    async def operation(self, messages, cancel_check=None):
        assert self is not parent
        try:
            await asyncio.Event().wait()
        finally:
            closed.set()
        yield "done", "不应返回"

    monkeypatch.setattr(LangChainAgent, "_run", operation)
    result = wrap_tool_fn("Task", registry.get("Task").fn, timeout=0.03)(task="合成任务")
    assert result.startswith("失败") and "超时" in result
    assert closed.wait(1), "外层工具已超时，子任务仍未收到取消"
