"""真 LangGraph + LangChain + 临时文件/脚本；模型确定性替身，不联网、不写用户数据。"""
from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import Field

from app.agents.runtime.events import RunContext
from app.agents.runtime.langchain_agent import LangChainAgent, LangChainAgentConfig
from app.agents.runtime.outcomes import reduce_run_outcome, to_feedback
from app.agents.runtime.project_graph import is_project_request
from app.agents.runtime.request_budget import RequestBudget
from app.agents.tools import ToolRegistry
from app.agents.tools import _file, _runner
from app.core.configuration.config import LLMConfig
from app.modules.pet.feedback import StateSnapshot
from app.modules.pet.state import PetState


class ProjectModel(BaseChatModel):
    scenario: str = "success"
    calls: list[str] = Field(default_factory=list)
    visible: list[list[str]] = Field(default_factory=list)

    @property
    def _llm_type(self):
        return "isolated-project-fixture"

    def bind_tools(self, tools, **kwargs):
        self.visible.append([t.name for t in tools])
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        user = next(m.content for m in reversed(messages) if isinstance(m, HumanMessage))
        try:
            payload = json.loads(user)
        except ValueError:
            payload = {}
        calls = []
        if "json_schema" in payload:
            if "accepted_plan" in payload:
                self.calls.append("replan")
                if self.scenario == "verbose_failure":
                    assert "AssertionError" in payload["evidence"][-1]["content"]
                answer = {"steps": [{"title": "修复", "instruction": "修复实现，保持验收脚本不变"}]}
            else:
                self.calls.append("plan")
                root = payload["default_workspace"]
                answer = {"goal": "实现加法模块与运行检查", "workspace": root,
                    "steps": [{"title": "实现", "instruction": "创建模块、说明和断言脚本"}],
                    "artifacts": ["calc.py", "README.md"],
                    "checks": [{"script_path": "check.py", "args": "", "purpose": "检查加法及负数输入"}]}
                if self.scenario == "escape_plan":
                    answer["artifacts"] = ["../escape.py"]
                if self.scenario == "invented_workspace":
                    answer["workspace"] = str(Path(root).parent / "other")
                if self.scenario == "invalid_plan":
                    answer = {"goal": "缺少字段"}
                if self.scenario == "two_steps":
                    answer["steps"].append({"title": "检查脚本", "instruction": "创建检查脚本"})
            content = "```json\n" + json.dumps(answer, ensure_ascii=False) + "\n```"
        elif "current_step" in payload:
            self.calls.append("execute")
            if isinstance(messages[-1], ToolMessage):
                content = "已经全部完成。[happy]"
            else:
                root = Path(payload["workspace"])
                if self.scenario == "missing_files":
                    content = "全部完成了。[proud]"  # 无真实工具，必须不能成功。
                elif payload["current_step"]["title"] == "修复":
                    if self.scenario == "tamper_check":
                        args = {"path": str(root / "check.py"),
                                "old_string": "assert add(2, 3) == 5", "new_string": "assert True"}
                    else:
                        args = {"path": str(root / "calc.py"), "old_string": "return a - b",
                                "new_string": "return a + b"}
                    calls = [{"name": "edit_file", "args": args, "id": "repair"}]
                    content = ""
                else:
                    broken = self.scenario in ("repair", "tamper_check", "no_replans", "verbose_failure")
                    files = {"calc.py": "def add(a, b):\n    return a " + ("-" if broken else "+") + " b\n",
                             "README.md": "# 加法演示\n运行 python check.py 检查。\n",
                             "check.py": "from calc import add\nassert add(2, 3) == 5\nassert add(-2, 3) == 1\nprint('CHECK_OK')\n"}
                    if self.scenario == "json_content":
                        files["README.md"] = '{"status":"unknown"}'
                    if self.scenario == "verbose_failure":
                        files["check.py"] = "print('x' * 3500)\n" + files["check.py"]
                    if self.scenario == "two_steps":
                        files = {k: v for k, v in files.items() if (k == "check.py") == (
                            payload["current_step"]["title"] == "检查脚本")}
                    calls = [{"name": "create_file", "args": {"path": str(root / name), "content": body},
                              "id": f"create-{payload['current_step']['title']}-{i}"} for i, (name, body) in enumerate(files.items())]
                    if self.scenario == "escape_execute":
                        calls = [{"name": "create_file", "args": {"path": str(root.parent / "escape.py"),
                                  "content": "oops"}, "id": "escape"}]
                    content = ""
        else:
            self.calls.append("chat")
            content = "你好。[happy]"
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=content, tool_calls=calls))])


@pytest.fixture
def project(tmp_path, monkeypatch):
    from app.agents.llm import provider
    from app.agents.tools import _unlock

    monkeypatch.setattr(_file, "_HOME", tmp_path)
    monkeypatch.setattr(_runner, "_HOME", tmp_path)
    monkeypatch.setattr(_unlock, "TOOL_UNLOCK", {1: ["read_text_file", "read_file"],
        4: ["create_file", "edit_file", "multi_edit"], 9: ["run_script"]})
    monkeypatch.setattr(_unlock, "is_loaded", lambda: True)
    # 这里只替换模型；生产 create_agent、StateGraph、middleware、registry 全部真实执行。
    def run(scenario="success", *, answer=True, budget=None, cfg=None, query="/project 创建加法小项目", cancel_at=None, level=10):
        model = ProjectModel(scenario=scenario)
        monkeypatch.setattr(provider, "create_model", lambda *a, **kw: model)
        registry = ToolRegistry()
        _file.register(registry)
        _runner.register(registry)
        cfg = cfg or LangChainAgentConfig(enable_checkpointer=False)
        agent = LangChainAgent(LLMConfig(api_key="fixture", model="fixture"), registry, "测试桌宠", cfg=cfg)
        agent._memory_block = lambda query="": ""
        confirmed = []
        def confirm(call, name, args):
            confirmed.append((call, name, args))
            return answer
        agent._confirm_ctrl.on_blocked(confirm)
        snapshot = StateSnapshot.from_state(PetState(level=level, feeling=90, strength_food=90, likability=80))
        context = RunContext("project-" + scenario, "project-" + scenario, "fixture", budget or RequestBudget(),
                             snapshot=snapshot)
        events, cancel = [], threading.Event()
        def collect(ev):
            events.append(ev)
            if cancel_at and cancel_at(ev):
                cancel.set()
        try:
            agent.run_sync_streaming([{"role": "user", "content": query}], context=context,
                                     on_event=collect, cancel_check=cancel.is_set, timeout=40)
        finally:
            agent.close()
        return events, model, context, confirmed, agent
    return run


@pytest.mark.parametrize("query,expected", [
    ("/project 做一个待办工具", True), ("请帮我开发一个小型项目", True),
    ("帮我写一个小游戏", True), ("请实现一个网页计时器", True),
    ("我想让学习更有效率，大肥鱼你能不能帮我做一个番茄钟小应用", True),
    ("能不能做项目？", False),
    ("你好", False), ("打开记事本", False), ("LangGraph 是否适合做项目？", False),
    ("帮我开发项目，先给计划", False), ("解释一下如何开发应用", False),
])
def test_project_routing(query, expected):
    assert is_project_request(query) is expected


def test_real_graph_builds_and_checks_project_once(project):
    events, model, ctx, confirmed, agent = project()
    completed = [e for e in events if e.kind == "completed"]
    assert len(completed) == 1
    assert completed[0].payload["status"] == "success", "\n".join(str((e.kind, e.payload.get("tool_name"),
        e.payload.get("status"), e.payload.get("content", "")[:1000])) for e in events)
    assert completed[0].payload["emotion"] == "proud"
    assert "plan" in model.calls and "replan" not in model.calls
    assert len(confirmed) == 1 and confirmed[0][1] == "run_script"
    tools = [e for e in events if e.kind == "tool"]
    assert len(tools) == ctx.budget.tool_calls == 7  # 三文件 + 三回读 + 一次真实脚本。
    assert ctx.budget.requests == 3  # 规划一次，执行调用工具和结束两次。
    assert all(e.payload["root_run_id"] == ctx.root_run_id for e in events)
    assert all("Task" not in names for names in model.visible)
    assert any("CHECK_OK" in e.payload.get("content", "") for e in tools)
    plan = next(e.payload for e in events if e.payload.get("event") == "project_plan")
    root = Path(plan["workspace"])
    assert (root / "calc.py").read_text("utf-8").endswith("return a + b\n")
    assert agent._tool_budget.chars_used > 100
    assert to_feedback(reduce_run_outcome(ctx, events), ctx).kind == "task_success"


def test_failed_check_replans_without_recreating_successful_files(project):
    events, model, ctx, confirmed, agent = project("repair")
    assert model.calls.count("replan") == 1
    assert events[-1].payload["status"] == "success", events[-1]
    assert len(confirmed) == 2
    tools = [e.payload for e in events if e.kind == "tool"]
    assert sum(e["tool_name"] == "create_file" for e in tools) == 3
    failed = next(e for e in tools if e["tool_name"] == "run_script" and e["status"] == "error")
    recovered = next(e for e in tools if e["tool_name"] == "run_script" and e["status"] == "ok")
    assert failed["tool_call_id"] in recovered["recovers_call_ids"]
    assert ctx.budget.requests == 6
    assert agent._tool_budget.chars_used == sum(len(e["content"]) for e in tools)


def test_steps_run_in_order_with_one_root_completion(project, monkeypatch):
    from app.agents.prompting import prompt_layer
    recalls = []
    monkeypatch.setattr(prompt_layer, "get_memory_block", lambda query="": recalls.append(query) or "")
    events, model, ctx, _, _ = project("two_steps")
    assert events[-1].payload["status"] == "success"
    assert ctx.budget.requests == 5
    stages = [e.payload["index"] for e in events if e.payload.get("phase") == "executing"]
    assert stages == [0, 1]
    assert sum(e.kind == "completed" for e in events) == 1
    assert recalls == ["创建加法小项目", "创建加法小项目"]


def test_verbose_check_does_not_hide_error_from_replanner(project):
    events, model, _, _, _ = project("verbose_failure")
    assert model.calls.count("replan") == 1
    assert events[-1].payload["status"] == "success"


@pytest.mark.parametrize("scenario,status,replans", [
    ("missing_files", "unknown", 1), ("escape_plan", "provider_error", 0),
    ("invented_workspace", "provider_error", 0), ("invalid_plan", "provider_error", 0),
    ("escape_execute", "blocked_by_policy", 0), ("tamper_check", "blocked_by_policy", 1),
])
def test_no_false_success_or_scope_escape(project, scenario, status, replans):
    events, model, ctx, confirmed, _ = project(scenario)
    assert events[-1].payload["status"] == status, events[-1]
    assert model.calls.count("replan") == replans
    assert to_feedback(reduce_run_outcome(ctx, events), ctx).kind == "neutral"
    if scenario == "tamper_check":
        assert len(confirmed) == 1  # 修改验收标准后不能再自动运行。


@pytest.mark.parametrize("answer,status", [(False, "rejected_by_user"), (None, "blocked_by_policy")])
def test_denial_stops_without_replanning_or_failure_feedback(project, answer, status):
    events, model, ctx, confirmed, _ = project(answer=answer)
    assert events[-1].payload["status"] == status
    assert len(confirmed) == 1
    assert "replan" not in model.calls
    assert not any(e.payload.get("tool_name") == "run_script" and e.payload.get("status") == "ok"
                   for e in events)
    assert to_feedback(reduce_run_outcome(ctx, events), ctx).kind == "neutral"


def test_budget_is_shared_and_stops_before_side_effects(project):
    events, model, ctx, _, _ = project(budget=RequestBudget(max_requests=1))
    assert ctx.budget.requests == 1 and ctx.budget.tool_calls == 0
    assert events[-1].payload["status"] == "blocked_by_policy"
    assert "目录：" in events[-1].payload["text"]
    assert "replan" not in model.calls


def test_no_replan_when_limit_zero(project):
    events, model, ctx, confirmed, _ = project("no_replans", cfg=LangChainAgentConfig(
        enable_checkpointer=False, project_max_replans=0))
    assert events[-1].payload["status"] == "partial"
    assert len(confirmed) == 1 and "replan" not in model.calls


def test_insufficient_budget_does_not_start_unfinishable_replan(project):
    events, model, ctx, _, _ = project("repair", budget=RequestBudget(max_requests=6))
    assert ctx.budget.requests == 3
    assert "replan" not in model.calls
    assert events[-1].payload["status"] == "partial"


def test_cancel_stops_before_verification(project):
    events, model, ctx, confirmed, _ = project(cancel_at=lambda ev: ev.kind == "tool")
    assert events[-1].payload["status"] == "cancelled"
    assert confirmed == [] and "replan" not in model.calls
    assert to_feedback(reduce_run_outcome(ctx, events), ctx).kind == "neutral"


def test_chat_has_no_planning_cost(project):
    events, model, ctx, _, _ = project(query="你好")
    assert model.calls == ["chat"] and ctx.budget.requests == 1
    assert events[-1].payload["status"] == "chat"


def test_level_cannot_be_bypassed_by_project_mode(project):
    events, model, ctx, confirmed, _ = project(level=1)
    assert events[-1].payload["status"] == "blocked_by_policy"
    assert ctx.budget.requests == 0 and ctx.budget.tool_calls == 0
    assert model.calls == [] and confirmed == []


def test_disabled_project_uses_existing_agent(project):
    events, model, ctx, _, _ = project(cfg=LangChainAgentConfig(
        enable_checkpointer=False, project_orchestration=False))
    assert model.calls == ["chat"]
    assert not any(e.payload.get("event", "").startswith("project_") for e in events)


def test_file_json_status_is_data_not_confirmation_sentinel(project):
    events, _, _, confirmed, _ = project("json_content")
    assert events[-1].payload["status"] == "success"
    assert len(confirmed) == 1


def test_unknown_verification_is_not_replayed(project, monkeypatch):
    from app.agents.runtime import project_graph
    actual = project_graph._checked_tool
    async def unknown(agent, name, args):
        if name == "run_script":
            return ("tool", name, json.dumps(args), "结果不明，可能已执行", "unknown", {"tool_call_id": "uncertain"})
        return await actual(agent, name, args)
    monkeypatch.setattr(project_graph, "_checked_tool", unknown)
    events, model, ctx, _, _ = project()
    assert events[-1].payload["status"] == "unknown"
    assert "replan" not in model.calls
    assert to_feedback(reduce_run_outcome(ctx, events), ctx).kind == "neutral"


def test_file_creation_is_exclusive_bounded_and_stays_in_roots(tmp_path, monkeypatch):
    monkeypatch.setattr(_file, "_HOME", tmp_path)
    monkeypatch.setattr(_file, "safe_roots", lambda home: [tmp_path])
    target = tmp_path / "nested" / "hello.py"
    assert "已新建" in _file.create_file(str(target), "print('你好')\n")
    assert "不会覆盖" in _file.create_file(str(target), "new")
    assert target.read_text("utf-8") == "print('你好')\n"
    assert "错误" in _file.create_file("relative.py", "text")
    assert "错误" in _file.create_file(str(tmp_path.parent / "escape.py"), "text")
    assert "错误" in _file.create_file(str(tmp_path / "big"), "文" * 100000)
    assert not list(tmp_path.rglob(".pet-create-*"))


def test_running_script_cancellation_stops_process(tmp_path, monkeypatch):
    import time
    from app.core.execution_context import current_request_cancel
    monkeypatch.setattr(_runner, "_HOME", tmp_path)
    script = tmp_path / "wait.py"
    script.write_text("import time\nfrom pathlib import Path\ntime.sleep(20)\nPath('late.txt').write_text('bad')\n")
    registry = ToolRegistry()
    _runner.register(registry)
    cancel = threading.Event()
    timer = threading.Timer(.2, cancel.set)
    token = current_request_cancel.set(cancel.is_set)
    started = time.monotonic()
    try:
        timer.start()
        result = registry.execute("run_script", {"script_path": str(script), "timeout_s": 10})
    finally:
        timer.cancel()
        timer.join()
        current_request_cancel.reset(token)
    assert result.status == "cancelled", result
    assert time.monotonic() - started < 5
    assert not (tmp_path / "late.txt").exists()
