"""离线复现在线衰减、反馈配额和状态恢复后的决策变化，不访问模型或用户数据。"""
from __future__ import annotations

import argparse
from dataclasses import asdict
from datetime import datetime
import json
from pathlib import Path

from app.agents.prompting.companion_policy import (
    build_budget_policy, build_proactive_policy, evaluate_tool,
)
from app.core.configuration.companion_config import companion_config
from app.modules.pet.feedback import FeedbackEvent, StateSnapshot, settle_feedback
from app.modules.pet.state import PetState


def run_balance_experiment():
    cfg = companion_config
    start = datetime(2026, 11, 19, 12).timestamp()
    trajectories = {}
    for mode in ("awake", "sleeping"):
        state = PetState.from_config()
        state.strength = 40 if mode == "sleeping" else 100
        rows = []
        for minute in range(480):
            state.tick(60, sleeping=mode == "sleeping", now=start + (minute + 1) * 60)
            if (minute + 1) % 60 == 0:
                rows.append({"hour": (minute + 1) // 60, "strength": state.strength,
                             "satiety": state.strength_food, "mood": state.feeling,
                             "health": state.health})
        trajectories[mode] = rows

    stress = {}
    for kind, same_task in (("task_success", False), ("task_failure", False),
                            ("task_success", True), ("care_feed", True)):
        state = PetState.from_config()
        state.feeling, state.likability = 50, 50
        total = dict(mood=0., favor=0., exp=0., satiety=0.)
        for i in range(100):
            event = FeedbackEvent(str(i), str(i), kind, "same" if same_task else str(i), start + i)
            delta = settle_feedback(state, event, cfg, now=start + i)
            for key in total:
                total[key] += getattr(delta, key)
        stress[f"{kind}_{'repeated' if same_task else 'distinct'}"] = total

    # 相同工具：失败使下一轮收紧，真实成功使状态恢复；不替换实际权限函数。
    state = PetState(feeling=34, strength_food=80, likability=50, level=8)
    loop = []
    for i, kind in enumerate((None, "task_failure", "task_success", "task_success")):
        if kind:
            event = FeedbackEvent(f"loop{i}", f"loop{i}", kind, str(i), start + i)
            settle_feedback(state, event, cfg, now=start + i)
        snapshot = StateSnapshot.from_state(state)
        loop.append({"event": kind or "initial", "snapshot": asdict(snapshot),
                     "tool": asdict(evaluate_tool(snapshot, "set_volume")),
                     "budget": asdict(build_budget_policy(snapshot, None)),
                     "proactive": asdict(build_proactive_policy(snapshot, {}, now=start + i))})

    checks = {
        "eight_hour_awake_remains_usable": all(trajectories["awake"][-1][key] > 40
                                               for key in ("strength", "satiety", "mood")),
        "sleep_does_not_create_food": trajectories["sleeping"][-1]["satiety"] < cfg.satiety.initial,
        "task_experience_has_daily_cap": stress["task_success_distinct"]["exp"] <= cfg.feedback_limits.task_exp_daily,
        "task_mood_has_daily_cap": stress["task_success_distinct"]["mood"] <= cfg.feedback_limits.task_mood_daily,
        "failure_has_daily_cap": -stress["task_failure_distinct"]["mood"] <= cfg.feedback_limits.failure_mood_daily,
        "repeated_task_is_cooled_down": stress["task_success_repeated"]["exp"] == cfg.event_hooks.task_success.exp,
        "care_has_no_task_experience": stress["care_feed_repeated"]["exp"] == 0,
        "failure_tightens_next_decision": loop[1]["tool"]["decision"] == "CONFIRM",
        "recovery_restores_decision_after_hysteresis": loop[-1]["tool"]["decision"] == "ALLOW",
    }
    return {"schema_version": 1, "offline": True, "passed": all(checks.values()),
            "limitations": "确定性机制仿真，不代表真实模型能力或长期用户研究结论",
            "config": {"leveling": asdict(cfg.leveling), "time_decay": asdict(cfg.time_decay),
                       "feedback_limits": asdict(cfg.feedback_limits)},
            "level_thresholds": {lv: cfg.leveling.threshold(lv) for lv in range(1, cfg.leveling.max_level + 1)},
            "trajectories": trajectories, "feedback_stress": stress, "closed_loop": loop,
            "checks": checks}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = run_balance_experiment()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"passed": result["passed"], "checks": result["checks"]}, ensure_ascii=False))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
