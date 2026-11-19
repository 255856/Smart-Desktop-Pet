"""桌宠养成数值配置：数值 + 范围 + 公式 + 钩子权重走 yaml。

设计原则：
  - 单源真相：`app/core/configuration/companion_config.yaml` 是默认表（仓库里提交）
  - 用户覆盖：`data/companion_config.yaml` 存在时优先（不提交，本地调试用）
  - dataclass 强类型：读 yaml 后用 dataclass 包，业务代码不要直接读 yaml
  - 不会抛：文件不存在 / 字段缺失走默认值，log.warning 而不是 raise

加载顺序（优先级 高 → 低）：
    `data/companion_config.yaml`（用户本地覆盖）
    `app/core/configuration/companion_config.yaml`（仓库默认）
    内置 _DEFAULTS（兜底）
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# 内置默认值（兜底）
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class _Range:
    """单维度数值范围 + 初始值。"""
    minimum: float = 0.0
    maximum: float = 100.0
    initial: float = 50.0

    def clamp(self, v: float) -> float:
        return max(self.minimum, min(self.maximum, v))


@dataclass(frozen=True)
class _QuantizeBand:
    """量化阈值。"""
    level_mid: int = 5
    level_high: int = 8
    low_below: float = 33.0    # <low_below → LOW
    mid_below: float = 67.0    # <mid_below → MID, 否则 HIGH
    hysteresis_low_to_mid: float = 40.0  # prev=LOW → 涨到这值才回 MID
    hysteresis_high_to_mid: float = 60.0  # prev=HIGH → 跌到这值才回 MID


@dataclass(frozen=True)
class _LevelingCfg:
    """累计经验门槛：ceil(base * (level - 1) ** exp)。"""
    base: float = 100.0
    exp: float = 1.5
    max_level: int = 10

    def threshold(self, level: int) -> int:
        return math.ceil(max(1, self.base) * max(0, level - 1) ** max(.1, self.exp))

    def level_for_exp(self, total: float) -> int:
        return next((lv for lv in range(max(1, self.max_level), 1, -1)
                     if total >= self.threshold(lv)), 1)


@dataclass(frozen=True)
class _TimeDecayCfg:
    """时间驱动衰减：每小时减饱食度等。"""
    satiety_per_hour: float = -0.833    # 24h -20 折算 per hour ≈ -0.833
    strength_per_hour: float = -6.0
    drink_per_hour: float = -3.0
    mood_per_hour: float = -0.5
    sleep_strength_per_hour: float = 12.0
    health_recovery_per_hour: float = 1.0
    health_loss_per_hour: float = -2.0
    mood_no_interact_48h: float = -5.0
    mood_low_satiety_extra_per_24h: float = -5.0  # sat<30 时额外扣


@dataclass(frozen=True)
class _HookDeltas:
    """单条事件钩子的 4 维数值增量。"""
    satiety: float = 0.0
    mood: float = 0.0
    favor: float = 0.0
    exp: float = 0.0


@dataclass(frozen=True)
class _EventHooks:
    """真实任务、有效闲聊及用户照料的反馈增量。"""
    task_success: _HookDeltas = field(default_factory=lambda: _HookDeltas(mood=8.0, exp=20.0, favor=1.0))
    task_failure: _HookDeltas = field(default_factory=lambda: _HookDeltas(mood=-3.0, favor=-0.5))
    chat: _HookDeltas = field(default_factory=lambda: _HookDeltas(mood=0.5, favor=0.1))
    user_feed: _HookDeltas = field(default_factory=lambda: _HookDeltas(satiety=15.0, mood=5.0))
    user_interact: _HookDeltas = field(default_factory=lambda: _HookDeltas(mood=3.0, favor=2.0))


@dataclass(frozen=True)
class _FeedbackLimits:
    chat_interval_seconds: float = 60
    chat_mood_daily: float = 3
    chat_favor_daily: float = 1
    task_exp_daily: float = 200
    task_mood_daily: float = 16
    task_favor_daily: float = 3
    failure_mood_daily: float = 9
    failure_favor_daily: float = 1.5
    care_interval_seconds: float = 60
    care_mood_daily: float = 10
    care_favor_daily: float = 3
    task_cooldown_seconds: float = 600
    receipt_days: int = 7


@dataclass(frozen=True)
class _ProactivePolicy:
    low_interval_multiplier: float = 2
    low_daily_cap: int = 2
    daily_cap: int = 6
    hunger_cooldown_seconds: float = 7200


@dataclass(frozen=True)
class _PersistenceCfg:
    """持久化。"""
    file: str = "data/pet_state.json"
    write_on_update: bool = True
    write_min_interval_seconds: int = 5      # 防抖：短时间内多次更新只写一次


@dataclass(frozen=True)
class _TraceCfg:
    """trace 日志。"""
    enabled: bool = True
    log_file: str = "data/companion_log.txt"
    max_lines_in_memory: int = 500           # trace 页读盘后保留多少行


@dataclass(frozen=True)
class _ToolUnlockCfg:
    """工具解锁（战令式）。

    levels: {等级: [工具名, ...]}，每级解锁的工具
    mcp_default_level: MCP 外部工具默认锁到的等级
    rewards_title: {等级: 奖励标题}
    celebrate: {等级: 真实升级时桌宠祝贺语}
    """
    levels: dict = field(default_factory=dict)
    mcp_default_level: int = 8
    mcp_levels: dict = field(default_factory=dict)
    rewards_title: dict = field(default_factory=dict)
    celebrate: dict = field(default_factory=dict)


@dataclass(frozen=True)
class CompanionConfig:
    """桌宠养成数值配置顶层 dataclass。"""
    satiety: _Range = field(default_factory=lambda: _Range(0, 100, 80))
    mood: _Range = field(default_factory=lambda: _Range(0, 100, 70))
    level: _Range = field(default_factory=lambda: _Range(1, 10, 1))
    favor: _Range = field(default_factory=lambda: _Range(0, 100, 50))
    quantize: _QuantizeBand = field(default_factory=_QuantizeBand)
    leveling: _LevelingCfg = field(default_factory=_LevelingCfg)
    time_decay: _TimeDecayCfg = field(default_factory=_TimeDecayCfg)
    event_hooks: _EventHooks = field(default_factory=_EventHooks)
    feedback_limits: _FeedbackLimits = field(default_factory=_FeedbackLimits)
    proactive_policy: _ProactivePolicy = field(default_factory=_ProactivePolicy)
    persistence: _PersistenceCfg = field(default_factory=_PersistenceCfg)
    trace: _TraceCfg = field(default_factory=_TraceCfg)
    tool_unlock: _ToolUnlockCfg = field(default_factory=_ToolUnlockCfg)


# ---------------------------------------------------------------------------
# yaml 加载
# ---------------------------------------------------------------------------

def _try_yaml_import():
    try:
        import yaml  # type: ignore
        return yaml
    except ImportError:
        return None


def _default_yaml_path() -> Path:
    """仓库内默认 yaml。"""
    return Path(__file__).resolve().parent / "companion_config.yaml"


def _user_yaml_path() -> Path:
    """用户本地覆盖 yaml (data/ 目录, 不提交)。"""
    return Path("data") / "companion_config.yaml"


def _read_yaml(path: Path) -> Optional[dict]:
    """读 yaml 文件, 不存在 / 出错返 None。"""
    if not path.is_file():
        return None
    yaml = _try_yaml_import()
    if yaml is None:
        log.warning("PyYAML 没装, 跳过 yaml 配置读取: %s", path)
        return None
    try:
        with path.open("r", encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    except Exception as e:  # noqa: BLE001
        log.warning("读 yaml 配置失败 %s: %s", path, e)
        return None


def _merge(base: dict, override: dict) -> dict:
    """递归合并 dict (override 覆盖 base)。

    浅拷贝, 不修改原 dict。list / scalar 直接 override 替换。
    """
    out = dict(base)
    for k, v in (override or {}).items():
        if k in out and isinstance(out[k], dict) and isinstance(v, dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def _build_from_dict(d: dict) -> CompanionConfig:
    """dict → CompanionConfig dataclass。

    每个段都建独立 dataclass，段内字段缺失走 dataclass 自己的 default。
    字段名不匹配时静默忽略（yaml 用户写错字段不抛，走内置默认）。
    """
    if not d:
        return CompanionConfig()

    def _filter_kwargs(cls, kwargs):
        """过滤掉 cls 不认识的字段, 避免 TypeError。"""
        import dataclasses
        field_names = {f.name for f in dataclasses.fields(cls)}
        known = {k: v for k, v in kwargs.items() if k in field_names}
        unknown = set(kwargs) - field_names
        if unknown:
            log.debug("companion_config: 忽略未知字段 %s", unknown)
        return known

    def _r(key, cls):
        sub = d.get(key) or {}
        return cls(**_filter_kwargs(cls, sub))

    def _tool_unlock():
        sub = d.get("tool_unlock") or {}
        # levels / rewards_title / celebrate 的 key 在 yaml 里是 int,
        # 但 dataclass 用 dict[str, ...] 存更安全 (yaml 可能读成 str key)
        levels = {}
        for k, v in (sub.get("levels") or {}).items():
            try:
                levels[int(k)] = list(v or [])
            except (TypeError, ValueError):
                continue
        rewards = {}
        for k, v in (sub.get("rewards_title") or {}).items():
            try:
                rewards[int(k)] = str(v)
            except (TypeError, ValueError):
                continue
        celeb = {}
        for k, v in (sub.get("celebrate") or {}).items():
            try:
                celeb[int(k)] = str(v)
            except (TypeError, ValueError):
                continue
        try:
            mcp_lvl = int(sub.get("mcp_default_level", 8) or 8)
        except (TypeError, ValueError):
            mcp_lvl = 8
        mcp_levels = {}
        raw_levels = sub.get("mcp_levels") or {}
        if isinstance(raw_levels, dict):
            for server, level in raw_levels.items():
                try:
                    mcp_levels[str(server)] = max(1, int(level))
                except (TypeError, ValueError):
                    log.warning("忽略无效 MCP 工具等级：%s", server)
        return _ToolUnlockCfg(
            levels=levels,
            mcp_default_level=max(1, mcp_lvl),
            mcp_levels=mcp_levels,
            rewards_title=rewards,
            celebrate=celeb,
        )

    def _hook(name):
        sub = (d.get("event_hooks") or {}).get(name) or {}
        from dataclasses import asdict
        defaults = asdict(getattr(_EventHooks(), name))
        return _HookDeltas(**{**defaults, **_filter_kwargs(_HookDeltas, sub)})

    return CompanionConfig(
        satiety=_r("satiety", _Range),
        mood=_r("mood", _Range),
        level=_r("level", _Range),
        favor=_r("favor", _Range),
        quantize=_r("quantize", _QuantizeBand),
        leveling=_r("leveling", _LevelingCfg),
        time_decay=_r("time_decay", _TimeDecayCfg),
        event_hooks=_EventHooks(
            task_success=_hook("task_success"),
            task_failure=_hook("task_failure"),
            chat=_hook("chat"),
            user_feed=_hook("user_feed"),
            user_interact=_hook("user_interact"),
        ),
        feedback_limits=_r("feedback_limits", _FeedbackLimits),
        proactive_policy=_r("proactive_policy", _ProactivePolicy),
        persistence=_r("persistence", _PersistenceCfg),
        trace=_r("trace", _TraceCfg),
        tool_unlock=_tool_unlock(),
    )


def load_companion_config() -> CompanionConfig:
    """读默认 yaml → 应用用户覆盖 → 构造 dataclass。

    缓存到模块级 singleton, 避免每次都 parse yaml。
    """
    global _cached
    if _cached is not None:
        return _cached

    base = _read_yaml(_default_yaml_path()) or {}
    user_override = _read_yaml(_user_yaml_path()) or {}
    merged = _merge(base, user_override)
    cfg = _build_from_dict(merged)
    _cached = cfg
    return cfg


_cached: Optional[CompanionConfig] = None


# ---------------------------------------------------------------------------
# 顶层 singleton: 业务代码直接 import `companion_config` 即可
# ---------------------------------------------------------------------------

def _reset_cache_for_tests() -> None:
    """测试用: 重新读 yaml。"""
    global _cached
    _cached = None


companion_config: CompanionConfig = load_companion_config()


__all__ = [
    "CompanionConfig", "_Range", "_QuantizeBand", "_LevelingCfg",
    "_TimeDecayCfg", "_HookDeltas", "_EventHooks",
    "_PersistenceCfg", "_TraceCfg",
    "load_companion_config", "_reset_cache_for_tests",
]
