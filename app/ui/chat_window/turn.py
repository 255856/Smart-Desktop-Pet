"""一轮回复的预算与生命周期状态；与 Qt 和窗口渲染解耦。"""
from dataclasses import dataclass


_TURN_FIRST_TOKEN_DEFAULT_S = 45.0
_TURN_BUDGET_DEFAULT_S = 300.0


def _as_budget_seconds(value, default: float) -> float:
    """配置值 → 秒。读不懂用默认值；<=0 表示**这条闸关掉**。"""
    try:
        sec = float(value)
    except (TypeError, ValueError):
        return float(default)
    if sec <= 0:
        return 0.0
    return sec


def _turn_budget_seconds(chat_cfg, raw_chat) -> "tuple[float, float]":
    """读出 (首字预算, 整轮预算)，单位秒。

    键名 `chat.first_token_timeout_s` / `chat.turn_budget_s` **不存在也能跑**
    —— 一律 get(key, default)，不硬依赖配置里已经写了这两个键（面板 /
    配置文件由主人慢慢加）。取值顺序：ChatConfig 字段（以后加了就自动生效）
    → config.yaml 的 chat 段 → 本文件的默认值。
    """
    raw = raw_chat if isinstance(raw_chat, dict) else {}

    def _pick(key: str, default: float) -> float:
        v = getattr(chat_cfg, key, None)
        if v is None:
            v = raw.get(key)
        return _as_budget_seconds(v, default)

    return (_pick("first_token_timeout_s", _TURN_FIRST_TOKEN_DEFAULT_S),
            _pick("turn_budget_s", _TURN_BUDGET_DEFAULT_S))


@dataclass
class ReplyTurn:
    first_token_s: float = _TURN_FIRST_TOKEN_DEFAULT_S
    budget_s: float = _TURN_BUDGET_DEFAULT_S
    started_at: float = 0.0
    first_progress_at: float = 0.0
    ended: bool = True
    aborted: bool = False

    def start(self, now: float) -> None:
        self.started_at = now
        self.first_progress_at = 0.0
        self.ended = False
        self.aborted = False

    def note_progress(self, now: float) -> bool:
        if self.first_progress_at:
            return False
        self.first_progress_at = now
        return True

    def timeout_ms(self, *, first: bool, now: float) -> int | None:
        seconds = self.first_token_s if first else self.budget_s
        if seconds <= 0:
            return None
        if not first:
            # 总预算从发出请求时计算，不能被后续进展不断续期。
            seconds -= max(0.0, now - (self.started_at or now))
        return int(max(1.0, seconds) * 1000)
