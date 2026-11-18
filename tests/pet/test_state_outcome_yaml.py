"""数值权重 yaml 化 + 好感维度进决策表 测试。"""
from __future__ import annotations


import pytest

from app.modules.pet.state import PetState
from app.core.configuration.companion_config import companion_config


# ---- apply_feed / apply_interact ----

def test_apply_feed_default_weight():
    """喂食: 饱食 +15, 心情 +5 (yaml 默认)."""
    s = PetState(strength_food=50, feeling=50)
    delta = s.apply_feed()
    assert s.strength_food == 65
    assert s.feeling == 55
    assert delta["food_delta"] == pytest.approx(15.0)
    assert delta["mood_delta"] == pytest.approx(5.0)


def test_apply_feed_amount_scales():
    """amount 倍率: 0.5 = 一半, 2.0 = 双倍."""
    s = PetState(strength_food=50, feeling=50)
    s.apply_feed(amount=2.0)
    assert s.strength_food == 80    # +30
    assert s.feeling == 60           # +10


def test_apply_interact_default_weight():
    """互动: 心情 +3, 好感 +2."""
    s = PetState(feeling=50, likability=50)
    delta = s.apply_interact()
    assert s.feeling == 53
    assert s.likability == 52


# ---- quantize 加 favor ----

def test_quantize_includes_favor():
    """PetState.quantize() 现在返 4 维 (mood, satiety, level, favor)."""
    s = PetState(feeling=70, strength_food=70, level=3, likability=85)
    q = s.quantize()
    assert set(q.keys()) == {"mood", "satiety", "level", "favor"}
    assert q["favor"] == "HIGH"   # 85 > 67

    s2 = PetState(feeling=70, strength_food=70, level=3, likability=15)
    q2 = s2.quantize()
    assert q2["favor"] == "LOW"   # 15 < 33

    s3 = PetState(feeling=70, strength_food=70, level=3, likability=50)
    q3 = s3.quantize()
    assert q3["favor"] == "MID"   # 50 in [33, 67]


def test_quantize_favor_uses_yaml_thresholds():
    """quantize_favor 走 yaml 阈值 (默认 33/67)."""
    s = PetState(likability=32)
    assert s.quantize_favor() == "LOW"

    s.likability = 68
    assert s.quantize_favor() == "HIGH"

    s.likability = 50
    assert s.quantize_favor() == "MID"


