"""真实中间件验证可信确认、参数绑定、取消和恰好一次执行。"""
import asyncio
import json

import pytest
from langgraph.prebuilt.tool_node import ToolCallRequest
from langchain_core.messages import ToolMessage

from app.agents.prompting.hallucination_guard import RiskyToolConfirm
from app.agents.runtime.events import RunContext, current_run_context, current_event_sink
from app.agents.runtime.request_budget import RequestBudget, current_request_budget
from app.core.execution_context import current_request_cancel
from app.modules.pet.state import PetState
from app.modules.pet.feedback import StateSnapshot


def request(name="run_script", args=None, call="one"):
    return ToolCallRequest(tool_call={"name": name, "args": args or {}, "id": call},
                           tool=None, state={}, runtime=None)


@pytest.mark.parametrize("second", ["observe", "click", "cancel"])
def test_parallel_desktop_calls_only_queue_reads(monkeypatch, second):
    from app.infra import windows_desktop
    from app.infra.desktop_plan import Window, current_plan

    windows = {name: Window(i, i, name, "demo.exe", 1) for i, name in enumerate(("甲", "乙"), 1)}
    monkeypatch.setattr(windows_desktop, "prepare", lambda steps: {
        s["window"]: windows[s["window"]] for s in steps})
    events = []

    def confirm(cid, name, args):
        assert current_plan.get().scope == {cid: windows[cid]}
        events.append(("确认", cid))
        return True

    async def execute(req):
        cid = req.tool_call["id"]
        await asyncio.sleep(.02)
        events.append(("执行", cid))
        return ToolMessage(content="ok", tool_call_id=cid)

    async def run():
        ctrl = RiskyToolConfirm()
        ctrl.on_blocked(confirm)
        gate = ctrl.as_middleware()
        token = current_run_context.set(RunContext("run", "root", "thread", RequestBudget()))
        cancel = current_request_cancel.set(lambda: second == "cancel" and ("执行", "甲") in events)
        try:
            steps = [{"window": "甲", "action": "observe"}, {"window": "乙", "action": "observe"}]
            if second == "click":
                steps[1].update(action="click", target="开始")
            return await asyncio.gather(*(gate.awrap_tool_call(request("desktop_control", {
                "steps": [step]}, step["window"]), execute) for step in steps))
        finally:
            current_request_cancel.reset(cancel)
            current_run_context.reset(token)

    first, other = asyncio.run(run())
    assert first.content == "ok"
    if second == "observe":
        assert events == [("确认", "甲"), ("执行", "甲"), ("确认", "乙"), ("执行", "乙")]
    else:
        assert events == [("确认", "甲"), ("执行", "甲")]
        assert json.loads(other.content)["status"] == ("cancelled" if second == "cancel" else "error")


@pytest.mark.parametrize("answer,count,status", [(True, 1, "ok"), (False, 0, "rejected"), (None, 0, "blocked")])
def test_user_confirmation_counts_and_replay(answer, count, status):
    async def run():
        ctrl = RiskyToolConfirm()
        ctrl.on_blocked(lambda *args: answer)
        calls = []
        async def handler(req):
            calls.append(req.tool_call)
            return ToolMessage(content='{"status":"ok"}', tool_call_id="one", name="run_script")
        gate = ctrl.as_middleware()
        req = request(args={"code": "print(1)", "__confirmed": True})
        result = await gate.awrap_tool_call(req, handler)
        assert json.loads(result.content)["status"] == status
        await gate.awrap_tool_call(req, handler)
        assert len(calls) == count
        if calls:
            assert "__confirmed" not in calls[0]["args"]
        changed = await gate.awrap_tool_call(request(args={"code": "different"}), handler)
        assert json.loads(changed.content)["status"] == "blocked"
        assert len(calls) == count
    asyncio.run(run())


def test_high_favor_does_not_confirm_and_preapproval_cannot_authorize():
    async def run():
        ctrl = RiskyToolConfirm()
        ctrl.set_companion_state(StateSnapshot.from_state(PetState(likability=100, feeling=100, level=10)))
        ctrl.confirm("one")
        async def handler(req):
            pytest.fail("无可信用户确认绝不能执行")
        result = await ctrl.as_middleware().awrap_tool_call(request(args={"__confirmed": True}), handler)
        assert json.loads(result.content)["status"] == "blocked"
    asyncio.run(run())


def test_medium_waits_before_handler_and_keeps_original_snapshot():
    async def run():
        import threading
        entered, release = threading.Event(), threading.Event()
        ctrl = RiskyToolConfirm()
        calls, events = [], []
        state = PetState(feeling=20, strength_food=80, likability=50, level=8)
        ctx = RunContext("run", "root", "thread", RequestBudget(), snapshot=StateSnapshot.from_state(state))
        ct = current_run_context.set(ctx)
        et = current_event_sink.set(events.append)
        def confirm(*args):
            entered.set()
            assert release.wait(2)
            return True
        ctrl.on_blocked(confirm)
        async def handler(req):
            calls.append(req)
            return ToolMessage(content="ok", tool_call_id="one", name="set_volume")
        try:
            task = asyncio.create_task(ctrl.as_middleware().awrap_tool_call(request("set_volume", {"volume": 10}), handler))
            while not entered.is_set():
                await asyncio.sleep(.01)
            assert calls == []
            assert events[0].payload["status"] == "awaiting_confirmation"
            assert ctx.budget.tool_seconds == 0 and ctx.budget.tool_calls == 0
            state.feeling = 100
            release.set()
            await task
            assert len(calls) == 1 and ctx.snapshot.mood == 20
        finally:
            current_event_sink.reset(et)
            current_run_context.reset(ct)
    asyncio.run(run())


def test_parameter_mutation_and_cancel_cannot_execute():
    async def run():
        for cancel in (False, True):
            ctrl = RiskyToolConfirm()
            def confirm(call, name, args):
                args["volume"] = 99
                return True
            ctrl.on_blocked(confirm)
            async def handler(req):
                pytest.fail("修改参数或取消后不可执行")
            token = current_request_cancel.set(lambda: cancel)
            try:
                result = await ctrl.as_middleware().awrap_tool_call(request("run_script", {"volume": 1}), handler)
                assert json.loads(result.content)["status"] in ("blocked", "cancelled")
            finally:
                current_request_cancel.reset(token)
    asyncio.run(run())


def test_registry_requires_bound_grant_and_shared_budget():
    from app.agents.tools._core import ToolRegistry, Tool
    from app.agents.runtime.langchain_agent import convert_tools
    async def run():
        reg = ToolRegistry()
        effects = []
        reg.register(Tool(name="calculate", description="fake", parameters={"type": "object", "properties": {}},
                          fn=lambda: effects.append(1) or "ok"))
        budget = RequestBudget(max_tool_calls=1)
        ctx = RunContext("run", "root", "thread", budget)
        ct = current_run_context.set(ctx)
        bt = current_request_budget.set(budget)
        try:
            assert reg.execute("calculate", {}).error_code == "missing_grant"
            tool = convert_tools(reg)[0]
            async def handler(req):
                return await tool.ainvoke({**req.tool_call, "type": "tool_call"})
            ctrl = RiskyToolConfirm()
            gate = ctrl.as_middleware()
            first = await gate.awrap_tool_call(request("calculate"), handler)
            assert first.artifact["status"] == "ok"
            second = await gate.awrap_tool_call(request("calculate", call="two"), handler)
            assert second.artifact["status"] == "blocked"
            assert effects == [1] and budget.tool_calls == 1
        finally:
            current_request_budget.reset(bt)
            current_run_context.reset(ct)
    asyncio.run(run())


def test_sensitive_memory_uses_real_confirmation_gate():
    async def run():
        ctrl = RiskyToolConfirm()
        asked = []
        ctrl.on_blocked(lambda *args: asked.append(args) or False)

        async def handler(req):
            pytest.fail("拒绝的内容不能写入记忆")

        req = request("remember_fact", {"content": "我的邮箱是 name@example.com", "__confirmed": True})
        result = await ctrl.as_middleware().awrap_tool_call(req, handler)
        assert json.loads(result.content)["status"] == "rejected"
        assert len(asked) == 1 and asked[0][1] == "remember_fact"

    asyncio.run(run())
