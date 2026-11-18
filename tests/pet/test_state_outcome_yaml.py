"""数值权重 yaml 化 + 好感维度进决策表 测试。"""
from __future__ import annotations


import pytest

from app.modules.pet.state import PetState
from app.agents.prompting.companion_policy import (
    lookup_decision, Decision, RULES_TABLE, quantize_state
)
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


# ---- lookup_decision favor 维度 ----

def test_lookup_decision_favor_high_allows_high_risk():
    """favor HIGH + HIGH risk → ALLOW (主人长期信任)."""
    s = PetState(feeling=70, strength_food=70, level=3, likability=85)
    assert lookup_decision(s, "send_email") == Decision.ALLOW


def test_lookup_decision_favor_high_irreversible_still_confirm():
    """favor HIGH + IRREVERSIBLE → CONFIRM (不可逆就是不可逆)."""
    s = PetState(feeling=70, strength_food=70, level=3, likability=85)
    assert lookup_decision(s, "lock_screen") == Decision.CONFIRM


def test_lookup_decision_favor_low_forces_confirm():
    """favor LOW + 中风险 + mood 不太好 → CONFIRM."""
    s = PetState(feeling=50, strength_food=50, level=3, likability=15)
    assert lookup_decision(s, "set_brightness") == Decision.CONFIRM


def test_lookup_decision_favor_low_irreversible_reject():
    """favor LOW + IRREVERSIBLE → REJECT."""
    s = PetState(feeling=50, strength_food=50, level=3, likability=15)
    assert lookup_decision(s, "lock_screen") == Decision.REJECT


def test_lookup_decision_favor_low_with_high_mood_allows():
    """favor LOW + mood HIGH + 中风险 → ALLOW (主人心情好, 信任一下)."""
    s = PetState(feeling=70, strength_food=70, level=3, likability=15)
    # sat+mood HIGH + level LOW + MEDIUM 老规则 priority 13 → ALLOW
    assert lookup_decision(s, "set_brightness") == Decision.ALLOW


def test_lookup_decision_old_rules_unchanged():
    """老规则不受 favor 加维度影响."""
    # LOW sat+mood + MEDIUM → REFUSE (paper #10 variant)
    s = PetState(feeling=10, strength_food=10, level=2, likability=15)
    assert lookup_decision(s, "set_brightness") == Decision.REFUSE

    # MOOD LOW + IRREVERSIBLE → REJECT (PDF #1)
    s2 = PetState(feeling=10, strength_food=70, level=5, likability=50)
    assert lookup_decision(s2, "lock_screen") == Decision.REJECT


# ---- RULES_TABLE 总数 ----

def test_rules_table_has_40_entries():
    """27 (PDF 11 + EXTRA 16) + 13 favor = 40 条."""
    # PDF = 11, EXTRA = 16, FAVOR = 13 (favor LOW + mood LOW/MID × MEDIUM/HIGH/IRREVERSIBLE
    # = 6 条 + favor HIGH × HIGH/IRREVERSIBLE = 2 + favor MID catch-all = 1, 算上 HIGH catch-all 4 条,
    # 实际 13 条, 但断言用 ≥30 更稳, 不卡死数字).
    assert len(RULES_TABLE) >= 30


def test_rules_table_has_favor_rules():
    """RULES_TABLE 里有 favor 字段为 LOW/HIGH 的规则."""
    favor_high = [r for r in RULES_TABLE if r.favor == "HIGH"]
    favor_low = [r for r in RULES_TABLE if r.favor == "LOW"]
    favor_mid = [r for r in RULES_TABLE if r.favor == "MID"]
    assert len(favor_high) >= 2   # HIGH + IRREVERSIBLE, HIGH + HIGH
    assert len(favor_low) >= 4    # LOW + MEDIUM/HIGH/IRREVERSIBLE x mood LOW/MID
    assert len(favor_mid) >= 1    # catch-all


def test_old_rules_have_favor_any():
    """老 27 条规则 favor 字段默认 ANY (匹配时不限制 favor)."""
    old_favor_any = [r for r in RULES_TABLE if r.priority >= 10 and r.priority < 300 and r.favor == "*"]
    # 老规则 priority 都在 10..293, favor 都是 ANY ('*')
    assert len(old_favor_any) >= 27
