"""按可信执行事件归约结果，模型结束生成并不等于任务成功。"""
from __future__ import annotations

from dataclasses import dataclass, field
import time

from app.agents.runtime.events import AgentEvent, RunContext
from app.modules.pet.feedback import FeedbackEvent


@dataclass(frozen=True)
class RunOutcome:
    root_run_id: str
    status: str
    tool_results: tuple[dict, ...] = field(default_factory=tuple)
    reason: str = ""


def reduce_run_outcome(context: RunContext, events: list[AgentEvent]) -> RunOutcome:
    results = [dict(e.payload) for e in events if e.kind == "tool"]
    errors = [e.payload for e in events if e.kind == "error"]
    explicit = [e.payload.get("status") for e in events if e.kind == "completed"]
    statuses = {r.get("status", "unknown") for r in results}
    overrides = {
        "cancelled": "cancelled", "cancel": "cancelled",
        "awaiting_confirmation": "awaiting_confirmation",
        "rejected": "rejected_by_user", "rejected_by_user": "rejected_by_user",
        "blocked": "blocked_by_policy", "denied": "blocked_by_policy",
        "blocked_by_policy": "blocked_by_policy",
    }
    for status in (*explicit, *(r.get("status") for r in results), *(e.get("status") for e in errors)):
        if status in overrides:
            return RunOutcome(context.root_run_id, overrides[status], tuple(results), str(status))
    if errors:
        return RunOutcome(context.root_run_id, "provider_error", tuple(results),
                          str(errors[-1].get("message", "模型请求失败")))
    # 只有明确关联到原调用的恢复结果才能覆盖失败。
    recovered = {r.get("recovers_call_id") for r in results if r.get("status") == "ok"}
    failures = [r for r in results if r.get("status") == "error"
                and (not r.get("tool_call_id") or r["tool_call_id"] not in recovered)]
    if failures:
        status = "partial" if "ok" in statuses else "failure"
    elif "unknown" in statuses:
        status = "unknown"
    elif results and statuses == {"ok"}:
        status = "success"
    else:
        status = "chat"
    return RunOutcome(context.root_run_id, status, tuple(results))


_PET_ONLY_TOOLS = frozenset({"feed_self", "get_pet_status", "play_animation",
                            "change_pet_emotion", "say_to_user", "clear_bubble"})


def to_feedback(outcome: RunOutcome, context: RunContext) -> FeedbackEvent:
    kind = "neutral"
    if context.origin == "user" and context.parent_run_id is None:
        if outcome.status == "chat":
            kind = "chat"
        elif outcome.status == "success" and any(
            r.get("tool_name") not in _PET_ONLY_TOOLS for r in outcome.tool_results
        ):
            kind = "task_success"
        elif outcome.status == "failure":
            kind = "task_failure"
    import hashlib
    import json
    evidence = [(r.get("tool_name"), r.get("args_digest")) for r in outcome.tool_results]
    task_key = hashlib.sha256(json.dumps(evidence, sort_keys=True).encode()).hexdigest()
    return FeedbackEvent(f"{context.root_run_id}:feedback", context.root_run_id,
                         kind, task_key, time.time())
