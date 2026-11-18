"""状态快照和结果反馈值对象；不依赖 Agent 或 Qt。"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


def calculate_feedback(state, event: "FeedbackEvent", cfg, *, now: float) -> "FeedbackDelta":
    """纯计算；配额和回执由状态管理器在同一次存档中更新。"""
    ledger = state.feedback_ledger
    limits = cfg.feedback_limits
    if event.event_id in ledger.get("receipts", {}):
        return FeedbackDelta(reason="duplicate")
    if event.occurred_at < now - limits.receipt_days * 86400 or event.occurred_at > now + 60:
        return FeedbackDelta(reason="expired")
    today = datetime.fromtimestamp(now).date().isoformat()
    daily = ledger.get("daily", {}) if ledger.get("day") == today else {}
    if event.kind == "chat":
        last = ledger.get("last_chat")
        if last is not None and now - last < limits.chat_interval_seconds:
            return FeedbackDelta(reason="chat_cooldown")
        hook = cfg.event_hooks.chat
        return FeedbackDelta(
            mood=min(hook.mood, max(0, limits.chat_mood_daily - daily.get("chat_mood", 0))),
            favor=min(hook.favor, max(0, limits.chat_favor_daily - daily.get("chat_favor", 0))),
            reason="chat")
    if event.kind == "task_success":
        last = ledger.get("tasks", {}).get(event.task_key)
        if last is not None and now - last < limits.task_cooldown_seconds:
            return FeedbackDelta(reason="task_cooldown")
        hook = cfg.event_hooks.task_success
        return FeedbackDelta(hook.mood, hook.satiety, hook.favor,
                             min(hook.exp, max(0, limits.task_exp_daily - daily.get("task_exp", 0))),
                             "task_success")
    if event.kind == "task_failure":
        hook = cfg.event_hooks.task_failure
        return FeedbackDelta(hook.mood, hook.satiety, hook.favor, 0, "task_failure")
    return FeedbackDelta(reason="neutral")


@dataclass(frozen=True)
class StateSnapshot:
    version: int
    captured_at: float
    mood: float
    satiety: float
    favor: float
    exp: float
    level: int
    mood_band: str
    satiety_band: str
    favor_band: str
    level_band: str

    @property
    def strength_food(self):
        return self.satiety

    @property
    def feeling(self):
        return self.mood

    @property
    def likability(self):
        return self.favor

    def stats_summary(self):
        return (f"Lv.{self.level} 饱食{self.satiety:.0f} 心情{self.mood:.0f} "
                f"好感{self.favor:.0f} 经验{self.exp:.0f} 状态版本{self.version}")

    @classmethod
    def from_state(cls, state):
        import time
        if isinstance(state, cls):
            return state
        q = state.quantize()
        return cls(state.version, time.time(), state.feeling, state.strength_food,
                   state.likability, state.exp, int(state.level), q["mood"],
                   q["satiety"], q["favor"], q["level"])

    def quantize(self) -> dict[str, str]:
        return {"mood": self.mood_band, "satiety": self.satiety_band,
                "favor": self.favor_band, "level": self.level_band}


@dataclass(frozen=True)
class FeedbackEvent:
    event_id: str
    root_run_id: str
    kind: str
    task_key: str
    occurred_at: float


@dataclass(frozen=True)
class FeedbackDelta:
    mood: float = 0.0
    satiety: float = 0.0
    favor: float = 0.0
    exp: float = 0.0
    reason: str = ""
