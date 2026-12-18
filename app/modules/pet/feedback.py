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
    def remaining(key, cap, gain):
        return min(max(0, gain), max(0, cap - daily.get(key, 0)))

    if event.kind in ("care_feed", "care_interact"):
        last = ledger.get("last_care")
        if last is not None and now - last < limits.care_interval_seconds:
            return FeedbackDelta(reason="care_cooldown")
        hook = cfg.event_hooks.user_feed if event.kind == "care_feed" else cfg.event_hooks.user_interact
        return FeedbackDelta(
            mood=remaining("care_mood", limits.care_mood_daily, hook.mood),
            satiety=max(0, hook.satiety),
            favor=remaining("care_favor", limits.care_favor_daily, hook.favor),
            reason="care")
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
        return FeedbackDelta(remaining("task_mood", limits.task_mood_daily, hook.mood),
                             hook.satiety,
                             remaining("task_favor", limits.task_favor_daily, hook.favor),
                             remaining("task_exp", limits.task_exp_daily, hook.exp),
                             "task_success")
    if event.kind == "task_failure":
        last = ledger.get("failures", {}).get(event.task_key)
        if last is not None and now - last < limits.task_cooldown_seconds:
            return FeedbackDelta(reason="failure_cooldown")
        hook = cfg.event_hooks.task_failure
        return FeedbackDelta(-remaining("failure_mood", limits.failure_mood_daily, -hook.mood),
                             0, -remaining("failure_favor", limits.failure_favor_daily, -hook.favor),
                             0, "task_failure")
    return FeedbackDelta(reason="neutral")


def settle_feedback(state, event: "FeedbackEvent", cfg, *, now: float) -> "FeedbackDelta":
    """单一结算入口；只修改内存，由主线程管理器原子持久化状态与回执。"""
    s = state
    delta = calculate_feedback(s, event, cfg, now=now)
    if delta.reason in ("duplicate", "expired"):
        return delta
    ledger = s.feedback_ledger
    cutoff = now - cfg.feedback_limits.receipt_days * 86400
    receipts = {k: v for k, v in ledger.get("receipts", {}).items() if v >= cutoff}
    receipts[event.event_id] = now
    ledger["receipts"] = receipts
    today = datetime.fromtimestamp(now).date().isoformat()
    if ledger.get("day") != today:
        ledger.update(day=today, daily={})
    daily = ledger.setdefault("daily", {})
    ledger["tasks"] = {k: v for k, v in ledger.get("tasks", {}).items()
                       if now - v < cfg.feedback_limits.task_cooldown_seconds}
    ledger["failures"] = {k: v for k, v in ledger.get("failures", {}).items()
                          if now - v < cfg.feedback_limits.task_cooldown_seconds}
    if delta.reason == "chat":
        ledger["last_chat"] = now
        for key, value in (("chat_mood", delta.mood), ("chat_favor", delta.favor)):
            daily[key] = daily.get(key, 0) + value
        s._last_interact_ts = now
    if delta.reason == "task_success":
        ledger["tasks"][event.task_key] = now
        for key, value in (("task_exp", delta.exp), ("task_mood", delta.mood),
                           ("task_favor", delta.favor)):
            daily[key] = daily.get(key, 0) + value
    if delta.reason == "task_failure":
        ledger["failures"][event.task_key] = now
        for key, value in (("failure_mood", -delta.mood), ("failure_favor", -delta.favor)):
            daily[key] = daily.get(key, 0) + value
    if delta.reason == "care":
        ledger["last_care"] = now
        s._last_interact_ts = now
        for key, value in (("care_mood", delta.mood), ("care_favor", delta.favor)):
            daily[key] = daily.get(key, 0) + value
    s.apply_feedback_delta(delta)
    s._fire_change()
    return delta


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
    strength: float = 100.0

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
                   q["satiety"], q["favor"], q["level"], state.strength)

    def care_scene(self, previous: str = "") -> str:
        """低体力和饥饿优先。体力沿用养成系统的低档进入和恢复阈值。"""
        from app.core.configuration.companion_config import companion_config
        q = companion_config.quantize
        if self.strength < (q.hysteresis_low_to_mid if previous == "low_energy" else q.low_below):
            return "low_energy"
        if self.satiety_band == "LOW":
            return "hungry"
        return "cheerful" if self.mood_band == "HIGH" else ""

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
