"""PetState 状态量化 + 反馈闭环单元测试。"""
from app.modules.pet.state import PetState
import pytest


def test_quantize_mood_three_levels():
    """feeling 80 → HIGH, 50 → MID, 20 → LOW。"""
    ps = PetState()
    ps.feeling = 80
    assert ps.quantize_mood() == "HIGH"
    ps.feeling = 50
    assert ps.quantize_mood() == "MID"
    ps.feeling = 20
    assert ps.quantize_mood() == "LOW"
    print("[OK] quantize_mood: HIGH/MID/LOW 三档正确")


def test_quantize_satiety_three_levels():
    """strength_food 80 → HIGH, 50 → MID, 10 → LOW。"""
    ps = PetState()
    ps.strength_food = 80
    assert ps.quantize_satiety() == "HIGH"
    ps.strength_food = 50
    assert ps.quantize_satiety() == "MID"
    ps.strength_food = 10
    assert ps.quantize_satiety() == "LOW"
    print("[OK] quantize_satiety: HIGH/MID/LOW 三档正确")


def test_quantize_level_three_levels():
    """level 1-4 LOW, 5-14 MID, 15+ HIGH。"""
    ps = PetState()
    ps.level = 1
    assert ps.quantize_level() == "LOW"
    ps.level = 4
    assert ps.quantize_level() == "LOW"
    ps.level = 5
    assert ps.quantize_level() == "MID"
    ps.level = 14
    assert ps.quantize_level() == "MID"
    ps.level = 15
    assert ps.quantize_level() == "HIGH"
    ps.level = 30
    assert ps.quantize_level() == "HIGH"
    print("[OK] quantize_level: 1-4/5-14/15+ 区间正确")


def test_quantize_returns_four_keys():
    """quantize() 一次性返回 mood/satiety/level/favor 四档 dict。"""
    ps = PetState()
    ps.feeling = 70
    ps.strength_food = 60
    ps.level = 12
    out = ps.quantize()
    assert set(out.keys()) == {"mood", "satiety", "level", "favor"}, (
        f"quantize 应返 4 键 (v23-3 加 favor). 实际: {out}"
    )
    assert out["mood"] in ("LOW", "MID", "HIGH")
    assert out["satiety"] in ("LOW", "MID", "HIGH")
    assert out["level"] in ("LOW", "MID", "HIGH")
    print(f"[OK] quantize 返回三键: {out}")


def test_quantize_hysteresis_prevents_boundary_jitter():
    """hysteresis: 进入 LOW 后上 40 才回 MID, 进入 HIGH 后低于 60 才回 MID。

    例: feeling=32 (LOW), 然后涨到 35 → 不抖回 MID (40 阈值)。
    例: feeling=68 (HIGH), 然后跌到 65 → 不抖回 MID (60 阈值)。
    """
    ps = PetState()
    # feeling=32 进入 LOW
    ps.feeling = 32
    assert ps.quantize_mood() == "LOW"
    # 涨到 35 还应是 LOW (不跳回 MID)
    ps.feeling = 35
    assert ps.quantize_mood(prev="LOW") == "LOW", (
        "v21-3 应 hysteresis: 进入 LOW 后, 35 仍 LOW"
    )
    # 涨到 40 → 越过 40 阈值, 回到 MID
    ps.feeling = 40
    assert ps.quantize_mood(prev="LOW") == "MID", (
        "v21-3 应 hysteresis: 进入 LOW 后, 40 应回 MID"
    )
    # feeling=68 HIGH
    ps.feeling = 68
    assert ps.quantize_mood() == "HIGH"
    # 跌到 65 → 不抖回 MID (60 阈值)
    ps.feeling = 65
    assert ps.quantize_mood(prev="HIGH") == "HIGH", (
        "v21-3 应 hysteresis: 进入 HIGH 后, 65 仍 HIGH"
    )
    print("[OK] quantize hysteresis 防边界抖动")


