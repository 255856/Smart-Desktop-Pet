"""维护界面的状态字段与校验；调试修改不结算经验奖励。"""
from __future__ import annotations

import copy
import math

from app.modules.pet.state import PetState


def state_fields() -> list[dict]:
    fields = [("strength", "体力"), ("strength_food", "饱食度"),
              ("strength_drink", "水分"), ("feeling", "心情"),
              ("health", "健康"), ("likability", "好感度")]
    return [dict(key=key, label=label, min=0, max=100, step="any") for key, label in fields] + [
        dict(key="money", label="金币", min=0, max=1_000_000_000, step="any"),
        dict(key="exp", label="累计经验", min=0, max=1_000_000_000, step="any"),
        dict(key="level", label="等级", min=1, max=PetState.max_level(), step=1),
    ]


def state_editor(state: PetState) -> dict:
    return {"ok": True, "fields": state_fields(), "version": state.version,
            "values": {item["key"]: getattr(state, item["key"]) for item in state_fields()}}


def edited_state(state: PetState, changes: dict) -> PetState:
    if not isinstance(changes, dict) or not changes:
        raise ValueError("请提供要修改的状态数据")
    schema = {item["key"]: item for item in state_fields()}
    candidate = copy.copy(state)
    for key, value in changes.items():
        spec = schema.get(key)
        if spec is None:
            raise ValueError("不支持修改此状态字段：" + str(key))
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(spec["label"] + "必须为数值")
        if not math.isfinite(value) or not spec["min"] <= value <= spec["max"]:
            raise ValueError(f'{spec["label"]}范围为 {spec["min"]}～{spec["max"]}')
        if key == "level" and value != int(value):
            raise ValueError("等级必须是整数")
        setattr(candidate, key, value)
    if "level" in changes:
        from app.core.configuration.companion_config import companion_config
        if "exp" not in changes:
            candidate.exp = companion_config.leveling.threshold(int(candidate.level))
        elif candidate.cal_level() != int(candidate.level):
            raise ValueError("累计经验与等级不一致；可只改其中一项，由系统同步另一项")
    candidate.level = candidate.cal_level()
    candidate.mode = candidate.cal_mode()
    candidate._bands = {}
    candidate.quantize()
    candidate.version = state.version + 1
    return candidate
