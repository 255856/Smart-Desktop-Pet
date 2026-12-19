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


def _resolved_lookups(results):
    """只归并同一收件人的查询重试，保留原始工具结果及所有真正的拒绝。"""
    import json

    def fields(result):
        args = result.get("args", {})
        try:
            parsed = json.loads(args) if isinstance(args, str) else args
        except ValueError:
            return {}
        return parsed if isinstance(parsed, dict) else {}

    verified = {}
    resolved = set()
    pending = {}
    for i, result in enumerate(results):
        if result.get("tool_name") == "send_email" and result.get("status") == "ok":
            sent = fields(result)
            pair = (sent.get("sender"), sent.get("recipient"))
            if all(isinstance(v, str) for v in pair):
                resolved.update(verified.pop(pair, ()))
            continue
        if result.get("tool_name") != "lookup_email":
            continue
        if result.get("status") == "ok":
            try:
                target = json.loads(result["content"])
            except (KeyError, ValueError, TypeError):
                continue
            if isinstance(target, dict):
                pair = (target.get("sender"), target.get("recipient"))
                if all(isinstance(v, str) for v in pair) and pair[1] in pending:
                    verified.setdefault(pair, []).extend(pending.pop(pair[1]))
        elif result.get("status") == "denied" and result.get("error_code") == "unverified_address":
            recipient = fields(result).get("contact")
            if not isinstance(recipient, str) or "@" not in recipient:
                continue
            pending.setdefault(recipient, []).append(i)
    return resolved


def reduce_run_outcome(context: RunContext, events: list[AgentEvent]) -> RunOutcome:
    events = [e for e in events if e.run_id == context.run_id
              or e.payload.get("root_run_id") == context.root_run_id]
    results = [dict(e.payload) for e in events if e.kind == "tool"]
    errors = [e.payload for e in events if e.kind == "error"]
    explicit = [e.payload.get("status") for e in events if e.kind in ("completed", "confirmation")]
    resolved = _resolved_lookups(results)
    effective = [r for i, r in enumerate(results) if i not in resolved]
    statuses = {r.get("status", "unknown") for r in effective}
    overrides = {
        "cancelled": "cancelled", "cancel": "cancelled",
        "awaiting_confirmation": "awaiting_confirmation",
        "rejected": "rejected_by_user", "rejected_by_user": "rejected_by_user",
        "blocked": "blocked_by_policy", "denied": "blocked_by_policy",
        "blocked_by_policy": "blocked_by_policy",
    }
    all_statuses = [*explicit, *(r.get("status") for r in effective), *(e.get("status") for e in errors)]
    # 取消优先；确认已恢复后不保留中途暂停状态。
    for status in ("cancelled", "cancel", "rejected_by_user", "rejected", "blocked_by_policy", "blocked", "denied"):
        if status in all_statuses:
            return RunOutcome(context.root_run_id, overrides[status], tuple(results), status)
    pending = [e for e in events if e.kind == "confirmation" and e.payload.get("status") == "awaiting_confirmation"]
    if ("awaiting_confirmation" in all_statuses and not pending) or any(
        not any(r.get("tool_call_id") == e.payload.get("tool_call_id") for r in results)
        for e in pending
    ):
        return RunOutcome(context.root_run_id, "awaiting_confirmation", tuple(results))
    if errors:
        return RunOutcome(context.root_run_id, "provider_error", tuple(results),
                          str(errors[-1].get("message", "模型请求失败")))
    # 只有明确关联到原调用的恢复结果才能覆盖失败。
    recovered = {call for r in results if r.get("status") == "ok"
                 for call in [r.get("recovers_call_id"), *r.get("recovers_call_ids", [])]}
    failures = [r for r in results if r.get("status") == "error"
                and (not r.get("tool_call_id") or r["tool_call_id"] not in recovered)]
    if failures:
        searched = any(r.get("tool_name") == "desktop_control" and r.get("error_code") == "desktop_music_partial"
                       for r in failures)
        status = "partial" if "ok" in statuses or searched else "failure"
    elif statuses - {"ok", "error"} or any(not r.get("tool_name") for r in results):
        status = "unknown"
    elif results and all(r.get("status") == "ok" or (
        r.get("status") == "error" and r.get("tool_call_id") in recovered
    ) for r in effective):
        status = "success"
    elif any(str(e.payload.get("text", e.payload.get("final_text", ""))).strip()
             for e in events if e.kind in ("text", "meta", "completed")):
        status = "chat"
    else:
        status = "unknown"
    projects = [e.payload for e in events if e.kind == "meta"
                and e.payload.get("event") == "project_outcome"]
    if projects:
        project = projects[-1]
        # 工具都成功也不等于项目验收成功，且不能用图自述抵消未恢复工具失败。
        project_status = project.get("status", "unknown")
        if project_status in overrides:
            return RunOutcome(context.root_run_id, overrides[project_status], tuple(results),
                              str(project.get("reason", "")))
        if project_status == "unknown":
            status = "unknown"
        elif not project.get("verified") or project_status != "success":
            status = "partial" if "ok" in statuses else "unknown"
        return RunOutcome(context.root_run_id, status, tuple(results), str(project.get("reason", "")))
    if any(e.kind == "meta" and e.payload.get("event") == "budget_closing" for e in events):
        return RunOutcome(context.root_run_id, "partial" if "ok" in statuses else "unknown", tuple(results),
                          "执行预算已到收尾边界，尚未确认完整任务完成")
    if status == "success" and any(e.kind == "meta" and e.payload.get("event") == "website_unverified"
                                   for e in events):
        return RunOutcome(context.root_run_id, "partial", tuple(results), "已请求打开网址，未核实搜索结果页")
    if status == "success" and any(e.kind == "meta" and e.payload.get("event") == "desktop_chat_hint"
                                   for e in events):
        return RunOutcome(context.root_run_id, "partial", tuple(results), "仅观察到会话标题线索")
    if status == "success" and any(e.kind == "meta" and e.payload.get("event") == "desktop_not_sent"
                                   for e in events):
        return RunOutcome(context.root_run_id, "partial", tuple(results), "草稿已复制，未发送")
    if status == "success" and any(e.kind == "meta" and e.payload.get("event") == "desktop_input_missing"
                                   for e in events):
        return RunOutcome(context.root_run_id, "partial", tuple(results), "已识别界面，未找到可定位的输入框")
    return RunOutcome(context.root_run_id, status, tuple(results))


_PET_ONLY_TOOLS = frozenset({"Task", "feed_self", "get_pet_status", "play_animation",
                            "change_pet_emotion", "say_to_user", "clear_bubble", "send_sticker"})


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
    evidence = sorted({(str(r.get("tool_name", "")), str(r.get("args_digest", "")))
                       for r in outcome.tool_results if r.get("status") == ("error" if kind == "task_failure" else "ok")
                       and r.get("tool_name") not in _PET_ONLY_TOOLS})
    task_key = hashlib.sha256(json.dumps(evidence, sort_keys=True).encode()).hexdigest()
    return FeedbackEvent(f"{context.root_run_id}:feedback", context.root_run_id,
                         kind, task_key, time.time())
