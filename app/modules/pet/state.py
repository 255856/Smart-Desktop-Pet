"""桌宠连续状态、累计成长与养成基础操作。"""
from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable, Optional

log = logging.getLogger(__name__)


class Mode(str, Enum):
    HAPPY = "Happy"
    NORMAL = "Normal"
    POOR = "PoorCondition"
    ILL = "Ill"

    @classmethod
    def from_string(cls, value: str) -> "Mode":
        """兼容旧版存档中的 Nomal 拼写。"""
        if value == "Nomal":
            return cls.NORMAL
        try:
            return cls(value)
        except ValueError:
            return cls.NORMAL


@dataclass
class PetState:
    version: int = 0
    feedback_ledger: dict = field(default_factory=dict)
    _bands: dict = field(default_factory=dict, repr=False)
    _change_signature: dict = field(default_factory=dict, repr=False)

    strength: float = 100.0
    strength_food: float = 100.0
    strength_drink: float = 100.0
    feeling: float = 80.0
    health: float = 100.0

    store_strength: float = 0.0
    store_strength_food: float = 0.0
    store_strength_drink: float = 0.0

    money: float = 100.0
    exp: float = 0.0
    level: int = 1
    likability: float = 0.0
    mode: Mode = Mode.NORMAL

    healthy_min: float = 40.0

    food_low: float = 25.0
    drink_low: float = 25.0
    feeling_low: float = 25.0

    night_multiplier: float = 1.3

    _last_interact_ts: float = 0.0

    feed_like_daily_cap: float = 5.0
    feed_like_date: str = ""
    feed_like_count: float = 0.0

    checkin_date: str = ""

    # 「拍一拍」互动记录（主人双击模型 —— 界面唯一的拍一拍入口）
    pat_total: int = 0             # 累计被拍次数
    pat_date: str = ""             # 最近一次被拍的日期（跨日自动清零今日计数）
    pat_count_today: int = 0       # 今天被拍次数
    pat_parts_today: dict = field(default_factory=dict)   # 今天各部位被拍次数
    pat_last_part: str = ""        # 最近一次被拍的部位
    pat_last_ts: float = 0.0       # 最近一次被拍的时间戳

    game_coin_daily_cap: float = 100.0
    game_coin_date: str = ""
    game_coin_count: float = 0.0

    on_mode_change: Optional[Callable[[Mode, Mode], None]] = None
    on_change: Optional[Callable[[], None]] = None
    on_level_up: Optional[Callable[[int], None]] = None

    def __post_init__(self):
        self._remember_signature()

    def _remember_signature(self):
        self._change_signature = {k: v for k, v in self.to_dict().items()
                                  if k not in ("version", "feedback_ledger", "bands")}

    @property
    def likability_max(self) -> float:
        return 100.0

    @property
    def feeling_max(self) -> float:
        return 100.0

    # 状态量化：把连续数值离散化为 LOW/MID/HIGH 三档，给 companion_policy 查表用。
    # 阈值 33 / 67，hysteresis 用 prev 防抖动，让"刚喂完食物"等瞬时变更不立刻跳档。

    @staticmethod
    def _quantize(value: float, hi: float = 100.0, prev: str = "MID") -> str:
        from app.core.configuration.companion_config import companion_config
        cfg = companion_config.quantize
        value = value * 100 / hi
        # 跨两档直接到目标；防抖只作用于相邻档。
        if prev == "LOW" and value < cfg.hysteresis_low_to_mid:
            return "LOW"
        if prev == "HIGH" and value > cfg.hysteresis_high_to_mid:
            return "HIGH"
        if value < cfg.low_below:
            return "LOW"
        return "HIGH" if value >= cfg.mid_below else "MID"

    def quantize_mood(self, prev: str = "MID") -> str:
        return self._quantize(self.feeling, prev=prev)

    def quantize_satiety(self, prev: str = "MID") -> str:
        return self._quantize(self.strength_food, prev=prev)

    def quantize_favor(self, prev: str = "MID") -> str:
        return self._quantize(self.likability, prev=prev)

    def quantize_level(self, prev: str = "MID") -> str:
        from app.core.configuration.companion_config import companion_config
        q = companion_config.quantize
        return "LOW" if self.level < q.level_mid else ("HIGH" if self.level >= q.level_high else "MID")

    def quantize(self, prev_state=None) -> dict[str, str]:
        previous = self._bands if prev_state is None else prev_state
        bands = {"mood": self.quantize_mood(previous.get("mood", "MID")),
                 "satiety": self.quantize_satiety(previous.get("satiety", "MID")),
                 "favor": self.quantize_favor(previous.get("favor", "MID")),
                 "level": self.quantize_level()}
        if prev_state is None:
            self._bands = bands
        return bands

    @classmethod
    def from_config(cls, cfg=None) -> "PetState":
        if cfg is None:
            from app.core.configuration.companion_config import companion_config
            cfg = companion_config
        return cls(strength_food=cfg.satiety.initial, feeling=cfg.mood.initial,
                   likability=cfg.favor.initial, level=int(cfg.level.initial))

    def apply_feedback_delta(self, delta) -> None:
        """数值应用不通知；状态管理器在更新回执后一并通知和保存。"""
        from app.core.configuration.companion_config import companion_config as cfg
        self.feeling = cfg.mood.clamp(self.feeling + delta.mood)
        self.strength_food = cfg.satiety.clamp(self.strength_food + delta.satiety)
        self.likability = cfg.favor.clamp(self.likability + delta.favor)
        self.exp = max(0, self.exp + delta.exp)
        self._maybe_levelup()
        self._reevaluate_mode()

    def _level_for_exp(self, exp: float, leveling) -> int:
        return leveling.level_for_exp(exp)

    # 喂食 / 互动钩子（跟 outcome 分离）

    def apply_feed(self, amount: float = 1.0) -> dict:
        """主人喂食钩子：走 yaml event_hooks.user_feed，返回 Δ 字典（trace 用）。

        amount 是倍率（1.0 = 默认）。amount < 0 = 减扣。
        """
        from app.core.configuration.companion_config import companion_config
        cfg = companion_config
        hook = cfg.event_hooks.user_feed
        before = (round(self.strength_food, 3), round(self.feeling, 3))
        self.strength_food = cfg.satiety.clamp(self.strength_food + hook.satiety * amount)
        self.feeling = cfg.mood.clamp(self.feeling + hook.mood * amount)
        log.debug("PetState.apply_feed(%.2f): food Δ=%.1f mood Δ=%.1f",
                  amount, hook.satiety * amount, hook.mood * amount)
        return {
            "food_delta": round(self.strength_food - before[0], 3),
            "mood_delta": round(self.feeling - before[1], 3),
        }

    def apply_interact(self, amount: float = 1.0) -> dict:
        """主人互动钩子: 走 yaml event_hooks.user_interact, 返回 Δ 字典。

        amount 是倍率 (1.0 = 默认 +3 心情 / +2 好感).
        """
        from app.core.configuration.companion_config import companion_config
        cfg = companion_config
        hook = cfg.event_hooks.user_interact
        before = (round(self.feeling, 3), round(self.likability, 3))
        self.feeling = cfg.mood.clamp(self.feeling + hook.mood * amount)
        self.likability = cfg.favor.clamp(self.likability + hook.favor * amount)
        self._last_interact_ts = time.time()
        log.debug("PetState.apply_interact(%.2f): mood Δ=%.1f fav Δ=%.1f",
                  amount, hook.mood * amount, hook.favor * amount)
        return {
            "mood_delta": round(self.feeling - before[0], 3),
            "favor_delta": round(self.likability - before[1], 3),
        }

    def normalize(self) -> None:
        # 把存档读入的数值钳制到合法范围（兼容旧版本越界值，如好感度曾随等级到 110）
        for _k in ("strength", "strength_food", "strength_drink",
                   "feeling", "health", "likability"):
            _hi = self.likability_max if _k == "likability" else 100.0
            setattr(self, _k, min(_hi, max(0.0, float(getattr(self, _k)))))
        for _k in ("store_strength", "store_strength_food", "store_strength_drink",
                   "money", "exp", "feed_like_count", "game_coin_count"):
            setattr(self, _k, max(0.0, float(getattr(self, _k))))
        # 等级上限跟 yaml 走 —— 工具解锁表最高就 max_level 级。
        # 旧存档可能留着越界等级（老版本公式曾算出 Lv.30）：面板会显示
        # 不存在的等级，「还差几级解锁」也会算错。钳回上限。
        self.level = max(self.cal_level(), max(1, min(self.max_level(), int(self.level))))

    @staticmethod
    def max_level() -> int:
        """等级上限（yaml leveling.max_level），读不到时兜底 10。"""
        try:
            from app.core.configuration.companion_config import companion_config
            return max(1, int(companion_config.leveling.max_level))
        except Exception:  # noqa: BLE001 - 配置读不到不该拖垮存档
            return 10

    def level_up_need(self) -> int:
        """到达下一级的累计经验门槛，满级返回当前等级门槛。"""
        from app.core.configuration.companion_config import companion_config
        return companion_config.leveling.threshold(min(self.level + 1, self.max_level()))

    @property
    def exp_to_next(self) -> float:
        return 0 if self.level >= self.max_level() else max(0.0, self.level_up_need() - self.exp)

    def cal_level(self) -> int:
        from app.core.configuration.companion_config import companion_config
        return self._level_for_exp(self.exp, companion_config.leveling)

    def cal_mode(self) -> Mode:
        realhel = 60
        if self.feeling >= 80:
            realhel -= 12
        if self.likability >= 80:
            realhel -= 12
        elif self.likability >= 40:
            realhel -= 6

        if self.health <= realhel:
            if self.health <= realhel / 2:
                return Mode.ILL
            return Mode.POOR

        realfel = 0.90
        if self.likability >= 80:
            realfel -= 0.20
        elif self.likability >= 40:
            realfel -= 0.10
        felps = self.feeling / self.feeling_max
        if felps >= realfel:
            return Mode.HAPPY
        if felps <= realfel / 2:
            return Mode.POOR
        return Mode.NORMAL

    def feed(self, *,
             strength_food: float = 0, strength_drink: float = 0,
             feeling: float = 0, health: float = 0,
             strength: float = 0, exp: float = 0,
             money_delta: float = 0, likability: float = 0) -> None:
        """通用入口：直接累加并裁剪到 [0, 100]。"""
        self.strength = min(100.0, max(0.0, self.strength + strength))
        self.strength_food = min(100.0, max(0.0, self.strength_food + strength_food))
        self.strength_drink = min(100.0, max(0.0, self.strength_drink + strength_drink))
        self.feeling = min(100.0, max(0.0, self.feeling + feeling))
        self.health = min(100.0, max(0.0, self.health + health))
        self.likability = min(self.likability_max, max(0.0, self.likability + likability))
        if exp:
            self.exp += exp
            self._maybe_levelup()
        if money_delta:
            self.money = max(0.0, self.money + money_delta)
        self._reevaluate_mode()
        self._fire_change()

    def eat_food(self, *,
                 strength: float = 0, strength_food: float = 0,
                 strength_drink: float = 0, feeling: float = 0,
                 health: float = 0, likability: float = 0,
                 exp: float = 0) -> None:
        """VPet 同款 EatFood：每个 food 数值一半入主值、一半入 store*。"""
        tmp = strength / 2.0
        self.strength = min(100.0, max(0.0, self.strength + tmp))
        self.store_strength = min(100.0, max(0.0, self.store_strength + tmp))

        tmp = strength_food / 2.0
        self.strength_food = min(100.0, max(0.0, self.strength_food + tmp))
        self.store_strength_food = min(100.0, max(0.0, self.store_strength_food + tmp))

        tmp = strength_drink / 2.0
        self.strength_drink = min(100.0, max(0.0, self.strength_drink + tmp))
        self.store_strength_drink = min(100.0, max(0.0, self.store_strength_drink + tmp))

        self.feeling = min(100.0, max(0.0, self.feeling + feeling))
        self.health = min(100.0, max(0.0, self.health + health))
        self.likability = min(self.likability_max, max(0.0, self.likability + likability))

        if exp:
            self.exp += exp
            self._maybe_levelup()
        self._reevaluate_mode()
        self._fire_change()

    def take_store(self, dt_seconds: float = 1.0, *, notify: bool = True) -> None:
        """储备以 5 分钟时间常数释放，速度与 tick 频率无关。"""
        ratio = -math.expm1(-max(0, dt_seconds) / 300.0)
        for name in ("strength", "strength_food", "strength_drink"):
            key = "store_" + name
            stored = max(0.0, getattr(self, key))
            released = stored * ratio
            # 储备在消化过程中持续消耗，满值时多余部分不会无限囤积，
            # 否则一餐能把饱食锁在 100 长达一天，看不到正常衰减。
            setattr(self, key, stored - released)
            setattr(self, name, min(100.0, getattr(self, name) + released))
        if notify:
            self._fire_change()

    def add_money(self, delta: float) -> None:
        self.money = max(0.0, self.money + delta)
        self._fire_change()

    def tick(self, dt_seconds: float, *, is_night: bool = False,
             talking_pause: bool = False, sleeping: bool = False,
             now: float | None = None) -> None:
        """只按在线时长推进；所有速率来自同一张小时参数表。

        睡眠恢复体力，食物和饮水照常消耗。闲置惩罚仅作用于超过
        48h 的在线时间片；系统休眠/离线的时长由管理器排除。
        """
        if talking_pause or dt_seconds <= 0:
            return
        from app.core.configuration.companion_config import companion_config
        cfg = companion_config.time_decay
        now = time.time() if now is None else now
        hours = dt_seconds / 3600.0
        mult = self.night_multiplier if is_night and not sleeping else 1.0
        old_food = self.strength_food
        for name, rate in (
            ("strength", cfg.sleep_strength_per_hour if sleeping else cfg.strength_per_hour * mult),
            ("strength_food", cfg.satiety_per_hour * mult),
            ("strength_drink", cfg.drink_per_hour * mult),
            ("feeling", cfg.mood_per_hour * mult),
        ):
            setattr(self, name, min(100.0, max(0.0, getattr(self, name) + rate * hours)))
        # 精确计算饱食跨过 30 的低饱食时长，避免一次大 tick 多扣心情。
        food_rate = cfg.satiety_per_hour * mult
        hungry_hours = hours if old_food < 30 else (
            max(0, hours - (old_food - 30) / -food_rate) if food_rate < 0 else 0)
        self.feeling += cfg.mood_low_satiety_extra_per_24h * hungry_hours / 24
        if self._last_interact_ts:
            idle_seconds = min(dt_seconds, max(0, now - self._last_interact_ts - 48 * 3600))
            self.feeling += cfg.mood_no_interact_48h * idle_seconds / 86400
        self.feeling = max(0.0, min(100.0, self.feeling))
        if self.strength_food < self.healthy_min and self.strength_drink < self.healthy_min and self.feeling < self.healthy_min:
            self.health = max(0.0, self.health + cfg.health_loss_per_hour * hours)
        elif self.strength_food > self.healthy_min and self.strength_drink > self.healthy_min and self.feeling > 60:
            self.health = min(100.0, self.health + cfg.health_recovery_per_hour * hours)
        self.take_store(dt_seconds, notify=False)
        self._reevaluate_mode()
        self._fire_change()

    def on_interact(self, *, feeling_gain: float = 0, likability_gain: float = 0,
                    feed: bool = False) -> None:
        """记录互动：抚摸/聊天/双击等。"""
        self._last_interact_ts = time.time()
        if feeling_gain:
            self.feeling = min(100.0, max(0.0, self.feeling + feeling_gain))
        if likability_gain:
            self.likability = min(self.likability_max,
                                  max(0.0, self.likability + likability_gain))
        if feed:
            self.feed(strength_food=20, strength_drink=20, feeling=10)
        self._reevaluate_mode()
        self._fire_change()

    # -- 「拍一拍」互动记录 --------------------------------------------------
    @property
    def pat_today(self) -> int:
        """今天被拍了几次（跨日自动归零，不用等下一次拍一拍才清）。"""
        if self.pat_date != self._today_str():
            return 0
        return int(self.pat_count_today)

    def record_pat(self, part: str = "") -> dict:
        """记一次「拍一拍」（双击模型 = model；控制台也能按部位触发）。

        今日计数跨自然日自动清零。返回 {'part', 'total', 'today', 'parts'}，
        给台词 / 记忆卡用。
        """
        today = self._today_str()
        if self.pat_date != today:
            self.pat_date = today
            self.pat_count_today = 0
            self.pat_parts_today = {}
        part = str(part or "").strip()
        if part:
            parts = dict(self.pat_parts_today or {})
            parts[part] = int(parts.get(part, 0)) + 1
            self.pat_parts_today = parts
        self.pat_total = int(self.pat_total) + 1
        self.pat_count_today = int(self.pat_count_today) + 1
        self.pat_last_part = part
        self.pat_last_ts = time.time()
        self._fire_change()
        return {"part": part, "total": self.pat_total,
                "today": self.pat_count_today,
                "parts": dict(self.pat_parts_today or {})}

    def pat_summary(self) -> str:
        """「拍一拍」小结（给聊天上下文 / 记忆卡用）。没拍过就返回空串。"""
        today = self.pat_today
        if not today:
            return ""
        return f"主人今天拍了我 {today} 次（累计 {int(self.pat_total)} 次）"

    def add_food_likability(self, like: float) -> float:
        """投喂好感：每日上限 feed_like_daily_cap 点，跨自然日重置。返回实际增加量。"""
        import datetime
        today = datetime.datetime.now().strftime("%Y-%m-%d")
        if self.feed_like_date != today:
            self.feed_like_date = today
            self.feed_like_count = 0.0
        like = max(0.0, float(like))
        allowed = max(0.0, self.feed_like_daily_cap - self.feed_like_count)
        added = min(like, allowed)
        self.feed_like_count += added
        if added > 0:
            self.likability = min(self.likability_max, self.likability + added)
            self._fire_change()
        return added

    @staticmethod
    def _today_str() -> str:
        import datetime
        return datetime.datetime.now().strftime("%Y-%m-%d")

    def has_checked_in_today(self) -> bool:
        """今天是否已签到。"""
        return self.checkin_date == self._today_str()

    def daily_checkin(self, reward: float = 100.0) -> tuple[bool, float]:
        """每日签到：每天一次，成功返回 (True, 金币)，已签过返回 (False, 0)。"""
        today = self._today_str()
        if self.checkin_date == today:
            return False, 0.0
        self.checkin_date = today
        reward = max(0.0, float(reward))
        self.money = max(0.0, self.money + reward)
        self._fire_change()
        return True, reward

    def add_game_reward(self, amount: float) -> float:
        """小游戏金币：每日上限 game_coin_daily_cap，跨自然日重置。返回实际发放。"""
        today = self._today_str()
        if self.game_coin_date != today:
            self.game_coin_date = today
            self.game_coin_count = 0.0
        amount = max(0.0, float(amount))
        added = min(amount, max(0.0, self.game_coin_daily_cap - self.game_coin_count))
        self.game_coin_count += added
        if added > 0:
            self.money = max(0.0, self.money + added)
            self._fire_change()
        return added

    def game_coin_remaining(self) -> float:
        """今日小游戏还可获得的金币额度。"""
        count = self.game_coin_count if self.game_coin_date == self._today_str() else 0.0
        return max(0.0, self.game_coin_daily_cap - count)

    def _reevaluate_mode(self) -> None:
        new_mode = self.cal_mode()
        if new_mode != self.mode:
            old = self.mode
            self.mode = new_mode
            log.info("PetState mode: %s → %s", old, new_mode)
            if self.on_mode_change is not None:
                try:
                    self.on_mode_change(old, new_mode)
                except Exception as e:
                    log.warning("on_mode_change 回调异常：%s", e)

    def _maybe_levelup(self) -> None:
        new_level = self.cal_level()
        if new_level > self.level:
            self.level = new_level
            log.info("PetState 升级到 Lv.%d (exp=%.1f)", self.level, self.exp)
            if self.on_level_up is not None:
                try:
                    self.on_level_up(self.level)
                except Exception as e:
                    log.warning("on_level_up 回调异常：%s", e)

    def _fire_change(self) -> None:
        before = self._change_signature
        self._remember_signature()
        if before == self._change_signature:
            return
        self.version += 1
        if self.on_change is not None:
            try:
                self.on_change()
            except Exception as e:
                log.warning("on_change 回调异常：%s", e)

    def to_dict(self) -> dict:
        return {
            "v": 4,
            "version": self.version,
            "bands": dict(self._bands),
            "feedback_ledger": self.feedback_ledger,
            "strength": self.strength,
            "strength_food": self.strength_food,
            "strength_drink": self.strength_drink,
            "feeling": self.feeling,
            "health": self.health,
            "money": self.money,
            "exp": self.exp,
            "level": self.level,
            "likability": self.likability,
            "store_strength": self.store_strength,
            "store_strength_food": self.store_strength_food,
            "store_strength_drink": self.store_strength_drink,
            "mode": self.mode.value,
            "last_interact": self._last_interact_ts,
            "feed_like_date": self.feed_like_date,
            "feed_like_count": self.feed_like_count,
            "checkin_date": self.checkin_date,
            "pat_total": self.pat_total,
            "pat_date": self.pat_date,
            "pat_count_today": self.pat_count_today,
            "pat_parts_today": dict(self.pat_parts_today or {}),
            "pat_last_part": self.pat_last_part,
            "pat_last_ts": self.pat_last_ts,
            "game_coin_date": self.game_coin_date,
            "game_coin_count": self.game_coin_count,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "PetState":
        v = d.get("v", 1)
        s = cls.from_config()
        s._bands = {k: v for k, v in (d.get("bands") or {}).items() if v in ("LOW", "MID", "HIGH")}
        s.version = max(0, int(d.get("version", 0)))
        s.feedback_ledger = dict(d.get("feedback_ledger") or {})
        for k in ("strength", "strength_food", "strength_drink",
                  "feeling", "health", "money", "exp", "level",
                  "likability", "store_strength", "store_strength_food",
                  "store_strength_drink"):
            if k in d:
                setattr(s, k, float(d[k]))
        if "mode" in d:
            s.mode = Mode.from_string(d["mode"])
        if "last_interact" in d:
            s._last_interact_ts = float(d["last_interact"])
        if "feed_like_date" in d:
            s.feed_like_date = str(d["feed_like_date"])
        if "feed_like_count" in d:
            s.feed_like_count = float(d["feed_like_count"])
        if "checkin_date" in d:
            s.checkin_date = str(d["checkin_date"])
        # 「拍一拍」记录（旧存档没有这些键 → 保持 0）
        try:
            s.pat_total = max(0, int(d.get("pat_total") or 0))
            s.pat_count_today = max(0, int(d.get("pat_count_today") or 0))
        except (TypeError, ValueError):
            s.pat_total = 0
            s.pat_count_today = 0
        s.pat_date = str(d.get("pat_date") or "")
        s.pat_last_part = str(d.get("pat_last_part") or "")
        try:
            s.pat_last_ts = float(d.get("pat_last_ts") or 0.0)
        except (TypeError, ValueError):
            s.pat_last_ts = 0.0
        parts = d.get("pat_parts_today")
        s.pat_parts_today = {}
        if isinstance(parts, dict):
            for k, v in parts.items():
                try:
                    s.pat_parts_today[str(k)] = max(0, int(v))
                except (TypeError, ValueError):
                    continue
        if "game_coin_date" in d:
            s.game_coin_date = str(d["game_coin_date"])
        if "game_coin_count" in d:
            s.game_coin_count = float(d["game_coin_count"])
        if v < 3:
            log.info("存档 v=%d 已升级到 v3（含 level 保存 + 平衡数值）", v)
        s.normalize()
        s._remember_signature()
        return s

    def stats_summary(self) -> str:
        # 「今天被拍 N 次」也进这一行 —— 它进聊天上下文，桌宠才真能说出
        # 「主人今天拍了我 3 次」这种话（互动记录 = 它的记忆）。
        pat = f"今天被拍{self.pat_today}次  " if self.pat_today else ""
        return (f"Lv.{self.level}  体力{self.strength:.0f}  "
                f"饱食{self.strength_food:.0f}  饮水{self.strength_drink:.0f}  "
                f"心情{self.feeling:.0f}  健康{self.health:.0f}  "
                f"好感{self.likability:.0f}/{self.likability_max:.0f}  "
                f"金币{self.money:.0f}  {pat}[{self.mode.value}]")


def is_night(now_ts: float | None = None) -> bool:
    import datetime
    ts = now_ts if now_ts is not None else time.time()
    t = datetime.datetime.fromtimestamp(ts).time()
    return t.hour >= 22 or t.hour < 6
