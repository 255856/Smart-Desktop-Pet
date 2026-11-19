"""规范化工具证据、真实状态与反馈映射。"""
import pytest

from app.agents.runtime.events import AgentEvent, RunContext
from app.agents.runtime.outcomes import reduce_run_outcome, to_feedback
from app.agents.runtime.request_budget import RequestBudget


def context(**kwargs):
    return RunContext("run", "run", "thread", RequestBudget(), **kwargs)


def tool(status, name="calculate", call="one", **kwargs):
    return AgentEvent("tool", "run", {"tool_name": name, "tool_call_id": call,
                                     "args_digest": name, "status": status, **kwargs})


@pytest.mark.parametrize("events,status,feedback", [
    ([], "unknown", "neutral"),
    ([AgentEvent("text", "run", {"text": "  "})], "unknown", "neutral"),
    ([AgentEvent("text", "run", {"text": "你好"})], "chat", "chat"),
    ([tool("ok")], "success", "task_success"),
    ([tool("error")], "failure", "task_failure"),
    ([tool("ok"), tool("error", call="two")], "partial", "neutral"),
    ([tool("unknown")], "unknown", "neutral"),
    ([tool("ok", "feed_self")], "success", "neutral"),
    ([tool("error"), tool("ok", call="retry", recovers_call_id="one")], "success", "task_success"),
    ([tool("ok"), AgentEvent("error", "run", {"status": "provider_error"})], "provider_error", "neutral"),
])
def test_outcomes(events, status, feedback):
    ctx = context()
    outcome = reduce_run_outcome(ctx, events)
    assert outcome.status == status
    assert to_feedback(outcome, ctx).kind == feedback


@pytest.mark.parametrize("status", ["cancelled", "awaiting_confirmation", "rejected_by_user", "blocked_by_policy"])
def test_interrupted_run_retains_side_effect_without_reward(status):
    ctx = context()
    outcome = reduce_run_outcome(ctx, [tool("ok"), AgentEvent("completed", "run", {"status": status})])
    assert outcome.status == status
    assert len(outcome.tool_results) == 1
    assert to_feedback(outcome, ctx).kind == "neutral"


def test_confirmation_resume_and_cancel_precedence():
    ctx = context()
    pending = AgentEvent("confirmation", "run", {"tool_call_id": "one", "status": "awaiting_confirmation"})
    assert reduce_run_outcome(ctx, [pending]).status == "awaiting_confirmation"
    assert reduce_run_outcome(ctx, [pending, tool("ok")]).status == "success"
    assert reduce_run_outcome(ctx, [pending, tool("cancelled")]).status == "cancelled"


@pytest.mark.parametrize("kwargs", [{"origin": "proactive"}, {"origin": "background"}, {"parent_run_id": "parent"}])
def test_non_user_roots_do_not_reward(kwargs):
    ctx = context(**kwargs)
    assert to_feedback(reduce_run_outcome(ctx, [tool("ok")]), ctx).kind == "neutral"


def test_unrelated_run_evidence_ignored():
    assert reduce_run_outcome(context(), [AgentEvent("tool", "other", {"status": "ok"})]).status == "unknown"


def test_failure_cooldown_key_uses_failed_tool_evidence():
    ctx = context()
    a = to_feedback(reduce_run_outcome(ctx, [tool("error", "calculate")]), ctx)
    b = to_feedback(reduce_run_outcome(ctx, [tool("error", "read_file")]), ctx)
    repeat = to_feedback(reduce_run_outcome(ctx, [tool("error", "calculate", call="retry")]), ctx)
    assert a.task_key != b.task_key
    assert a.task_key == repeat.task_key


@pytest.mark.parametrize("verified,tools,status", [
    (False, [tool("ok")], "partial"),
    (True, [tool("ok"), tool("error", call="failed")], "partial"),
    (True, [tool("ok")], "success"),
])
def test_project_acceptance_and_tool_evidence_must_both_pass(verified, tools, status):
    ctx = context()
    project = AgentEvent("meta", ctx.run_id, {"event": "project_outcome", "verified": verified,
        "status": "success" if verified else "partial", "reason": "交付检查"})
    outcome = reduce_run_outcome(ctx, [*tools, project])
    assert outcome.status == status
    assert to_feedback(outcome, ctx).kind == ("task_success" if status == "success" else "neutral")
