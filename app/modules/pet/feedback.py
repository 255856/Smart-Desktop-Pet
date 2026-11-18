"""状态快照和结果反馈值对象；不依赖 Agent 或 Qt。"""
from __future__ import annotations

from dataclasses import dataclass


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
