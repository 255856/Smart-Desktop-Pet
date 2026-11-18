"""离线状态消融：固定工具与模型输出，通过真实执行闸和反馈公式测机制。

结果不代表真实模型泛化、用户满意度或长期研究；输出路径由调用者明确指定。
"""
from __future__ import annotations

import argparse
import asyncio
from dataclasses import asdict
import json
from pathlib import Path
import tempfile
from unittest.mock import patch

from langgraph.prebuilt.tool_node import ToolCallRequest
from app.agents.runtime.events import AgentEvent, RunContext, current_run_context
from app.agents.runtime.outcomes import reduce_run_outcome, to_feedback
from app.agents.runtime.request_budget import RequestBudget, current_request_budget
from app.agents.prompting.companion_policy import build_proactive_policy
from app.agents.prompting.hallucination_guard import RiskyToolConfirm, build_state_strategy
from app.agents.runtime.langchain_agent import convert_tools
from app.agents.tools._core import Tool, ToolRegistry
from app.core.configuration.companion_config import CompanionConfig
from app.modules.pet.feedback import StateSnapshot, calculate_feedback
from app.modules.pet.state import PetState


async def _group(group):
    state = PetState(feeling=34, strength_food=80, likability=50, level=8)
    rows = []
    for index, (tool_name, succeeds, approve) in enumerate([
        ("set_volume", False, True), ("set_volume", True, True),
        ("run_script", True, False), ("run_script", True, True)]):
        snapshot = StateSnapshot.from_state(state)
        budget = RequestBudget()
        budget.apply_policy(snapshot if group in ("C", "D") else None)
        ctx = RunContext(f"{group}-{index}", f"{group}-{index}", group, budget,
                         snapshot=snapshot if group in ("C", "D") else None)
        events, calls, confirmations = [], [], []
        registry = ToolRegistry()
        def action():
            calls.append(1)
            return "已完成" if succeeds else "错误：离线假工具执行失败"
        registry.register(Tool(name=tool_name, description="离线工具", parameters={"type": "object", "properties": {}}, fn=action))
        tool = convert_tools(registry)[0]
        ctrl = RiskyToolConfirm()
        def confirm(*_args):
            confirmations.append(1)
            return approve
        ctrl.on_blocked(confirm)
        ct, bt = current_run_context.set(ctx), current_request_budget.set(budget)
        try:
            budget.claim("fixed_fake_model")
            request = ToolCallRequest(tool_call={"name": tool_name, "args": {}, "id": str(index)}, tool=None, state={}, runtime=None)
            async def handler(req):
                return await tool.ainvoke({**req.tool_call, "type": "tool_call"})
            result = await ctrl.as_middleware().awrap_tool_call(request, handler)
            artifact = result.artifact or {}
            status = artifact.get("status")
            if status is None:
                status = json.loads(result.content).get("status", "unknown")
            events.append(AgentEvent("tool", ctx.run_id, {"status": status, "tool_name": tool_name,
                "tool_call_id": str(index), "args_digest": "fixed"}))
            outcome = reduce_run_outcome(ctx, events)
            feedback = to_feedback(outcome, ctx)
            delta = calculate_feedback(state, feedback, CompanionConfig(), now=feedback.occurred_at)
            if group == "D":
                state.apply_feedback_delta(delta)
                state._fire_change()
            after = StateSnapshot.from_state(state)
            rows.append({"run_id": ctx.run_id, "snapshot": asdict(snapshot),
                "prompt_state": build_state_strategy(snapshot) if group != "A" else "",
                "status": outcome.status, "executions": len(calls), "confirmations": len(confirmations),
                "feedback": feedback.kind if group == "D" else "disabled", "after": asdict(after),
                "budget": {"requests": budget.requests, "max_requests": budget.max_requests,
                           "tools": budget.tool_calls, "max_tools": budget.max_tool_calls},
                "proactive_daily_cap": build_proactive_policy(after, {}, now=after.captured_at).daily_cap if group == "D" else 0})
        finally:
            current_run_context.reset(ct)
            current_request_budget.reset(bt)
    return {"group": group, "rows": rows, "completed": sum(r["status"] == "success" for r in rows),
            "executions": sum(r["executions"] for r in rows),
            "confirmations": sum(r["confirmations"] for r in rows),
            "model_requests": sum(r["budget"]["requests"] for r in rows)}


def run_experiment():
    async def run():
        return [await _group(group) for group in "ABCD"]
    # 独立评测不写用户日志和运行数据库。
    with tempfile.TemporaryDirectory(prefix="desktop-pet-ablation-") as directory:
        with patch("app.agents.memory._companion_log._default_log_path", return_value=Path(directory)/"trace.jsonl"):
            groups = asyncio.run(run())
    return {"schema_version": 2, "offline": True, "model": "fixed_fake_model",
            "limitations": "机制验证；未运行真实模型泛化或长期用户研究", "groups": groups}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = run_experiment()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    for group in result["groups"]:
        print(f"{group['group']}: 完成 {group['completed']}/4，执行 {group['executions']}，确认 {group['confirmations']}，模型请求 {group['model_requests']}")


if __name__ == "__main__":
    main()
