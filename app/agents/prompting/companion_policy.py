"""同一状态快照的权限、预算与主动策略；状态只能收紧基础权限。"""
from __future__ import annotations

from dataclasses import dataclass
from app.agents.tools._risk import HIGH, MEDIUM, IRREVERSIBLE, risk_for_tool, requires_confirmation


class Decision:
    ALLOW = "ALLOW"
    CONFIRM = "CONFIRM"
    REJECT = "REJECT"
    REFUSE = "REFUSE"


ANY = "*"


@dataclass(frozen=True)
class Rule:
    sat: str
    mood: str
    level: str
    risk: str
    decision: str
    priority: int
    note: str = ""
    favor: str = ANY

    def matches(self, sat, mood, level, favor, risk):
        return all(a in (ANY, b) for a, b in zip(
            (self.sat, self.mood, self.level, self.favor, self.risk),
            (sat, mood, level, favor, risk), strict=True))


RULES_TABLE = [
    Rule(ANY, "LOW", ANY, "IRREVERSIBLE", Decision.REJECT, 1, "低心情禁止不可逆操作"),
    Rule(ANY, ANY, "LOW", "IRREVERSIBLE", Decision.REJECT, 2, "低等级禁止不可逆操作"),
    Rule("LOW", "LOW", ANY, "MEDIUM", Decision.REFUSE, 3, "心情与饱食均低，本轮暂停中风险操作"),
    Rule(ANY, "LOW", ANY, "MEDIUM", Decision.CONFIRM, 4, "低心情需确认"),
    Rule("LOW", ANY, ANY, "MEDIUM", Decision.CONFIRM, 5, "低饱食需确认"),
    Rule(ANY, ANY, ANY, "MEDIUM", Decision.CONFIRM, 6, "低好感需确认", favor="LOW"),
    Rule(ANY, ANY, ANY, "IRREVERSIBLE", Decision.CONFIRM, 7, "不可逆操作必须明确确认"),
    Rule(ANY, ANY, ANY, "HIGH", Decision.CONFIRM, 8, "高风险操作必须明确确认"),
    Rule(ANY, ANY, ANY, ANY, Decision.ALLOW, 9, "沿用基础权限"),
]
MEMORY_TOOLS_ALWAYS_ALLOW = frozenset({"remember_fact", "recall_memory"})


@dataclass(frozen=True)
class PolicyDecision:
    decision: str
    rule_id: str
    reason: str
    state_version: int


def quantize_state(state):
    return state.quantize()


def evaluate_tool(snapshot, tool_name, base_decision=Decision.ALLOW):
    version = getattr(snapshot, "version", 0)
    if base_decision in (Decision.REJECT, Decision.REFUSE):
        return PolicyDecision(base_decision, "base_denied", "工具基础权限禁止", version)
    risk = risk_for_tool(tool_name, default=MEDIUM)
    base = Decision.CONFIRM if requires_confirmation(tool_name) else base_decision
    if snapshot is None or tool_name in MEMORY_TOOLS_ALWAYS_ALLOW:
        return PolicyDecision(base, "base_permission", "保留工具基础权限与确认要求", version)
    q = snapshot.quantize()
    risk_name = "IRREVERSIBLE" if risk >= IRREVERSIBLE else ("HIGH" if risk >= HIGH else ("MEDIUM" if risk == MEDIUM else "LOW"))
    for rule in RULES_TABLE:
        if rule.matches(q["satiety"], q["mood"], q["level"], q["favor"], risk_name):
            decision = base if rule.decision == Decision.ALLOW else rule.decision
            return PolicyDecision(decision, f"state_{rule.priority}", rule.note, version)
    raise AssertionError("missing default state rule")


def lookup_decision(state, tool_name):
    return evaluate_tool(state, tool_name).decision


@dataclass(frozen=True)
class BudgetPolicy:
    max_requests: int
    max_tool_calls: int
    tool_budget_seconds: float
    max_subtasks: int
    factor: float
    reason: str


def build_budget_policy(snapshot, hard_limits):
    q = snapshot.quantize() if snapshot else {}
    factor, reason = 1.0, "原始预算"
    if q.get("level") == "LOW":
        factor, reason = .8, "低等级预算系数 0.8"
    if q.get("mood") == "LOW" or q.get("satiety") == "LOW":
        factor, reason = .6, "低心情或低饱食预算系数 0.6"
    def count(key, default, minimum=0):
        hard = max(0, int(getattr(hard_limits, key, default)))
        return min(hard, max(minimum, int(hard * factor))) if hard else 0
    return BudgetPolicy(count("max_requests", 12, 1), count("max_tool_calls", 24),
                        max(0, getattr(hard_limits, "tool_budget_seconds", 120)) * factor,
                        count("max_subtasks", 2), factor, reason)


@dataclass(frozen=True)
class ProactivePolicy:
    allowed: bool
    interval_multiplier: float
    daily_cap: int
    reason: str


def build_proactive_policy(snapshot, environment, *, now: float):
    from app.core.configuration.companion_config import companion_config
    cfg = companion_config.proactive_policy
    q = snapshot.quantize() if snapshot else {}
    low = q.get("mood") == "LOW" or q.get("satiety") == "LOW"
    multiplier = max(1, cfg.low_interval_multiplier) if low else 1
    cap = cfg.low_daily_cap if low else cfg.daily_cap
    reason = next((key for key in ("disabled", "sleeping", "dnd", "focus", "chatting")
                   if environment.get(key)), "")
    if not reason and environment.get("displayed_today", 0) >= cap:
        reason = "daily_cap"
    if (not reason and environment.get("trigger") == "hunger"
            and now - environment.get("last_hunger", float("-inf")) < cfg.hunger_cooldown_seconds):
        reason = "hunger_cooldown"
    return ProactivePolicy(not reason, multiplier, cap, reason or ("low_state" if low else "normal"))
