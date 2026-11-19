"""状态系统单元测试。"""
import pytest
import math
import time
from app.modules.pet.state import PetState, Mode, is_night


def test_eight_hour_session_keeps_state_usable_and_sleep_only_restores_energy():
    s = PetState.from_config()
    for _ in range(480):
        s.tick(60, now=1_800_000_000)
    assert s.strength == pytest.approx(52)
    assert s.strength_food == pytest.approx(73.336)
    assert s.feeling == pytest.approx(66)
    assert s.health == 100
    food, drink, energy = s.strength_food, s.strength_drink, s.strength
    s.tick(3600, sleeping=True, now=1_800_003_600)
    assert s.strength == pytest.approx(energy + 12)
    assert s.strength_food < food and s.strength_drink < drink


def test_long_absence_penalty_scales_with_elapsed_online_time():
    now = time.time()
    s = PetState.from_config()
    s._last_interact_ts = now - 50 * 3600
    s.tick(3600, now=now)
    assert s.feeling == pytest.approx(70 - .5 - 5 / 24)


@pytest.mark.parametrize("step", [1, 10, 60])
def test_tick_frequency_does_not_change_rates_or_store_release(step):
    s = PetState(strength=50, strength_food=80, strength_drink=80, feeling=70,
                 store_strength=10)
    for _ in range(600 // step):
        s.tick(step, now=1_800_000_000)
    assert s.strength == pytest.approx(49 + 10 * (1 - math.exp(-2)))
    assert s.strength_food == pytest.approx(80 - .833 / 6)
    assert s.feeling == pytest.approx(70 - .5 / 6)
    before = s.to_dict()
    s.tick(0)
    assert s.to_dict() == before


def test_loading_old_save_preserves_earned_level_and_accumulated_experience():
    s = PetState.from_dict({"exp": 80, "level": 5})
    assert s.exp == 80 and s.level == 5
    s = PetState.from_dict({"exp": 100, "level": 1})
    assert s.level == 2 and s.exp_to_next == 183
    s.level = 10
    assert s.exp_to_next == 0


def test_buying_food_cannot_bypass_task_experience_settlement():
    from app.modules.pet.works import Item, apply_food
    s = PetState(strength_food=50, money=100, exp=80)
    item = Item(name="测试食物", type="Meal", exp=500, price=5, strength_food=20)
    assert apply_food(s, item)
    assert s.money == 95 and s.strength_food == 60 and s.store_strength_food == 10
    assert s.exp == 80 and s.level == 1


def test_full_stats_do_not_preserve_food_reserves_indefinitely():
    s = PetState(strength_food=100, strength_drink=100, store_strength_food=20,
                 store_strength_drink=20)
    for _ in range(120):
        s.tick(30, now=1_800_000_000)
    assert s.store_strength_food < .001
    assert s.strength_food < 99.8 and s.strength_drink < 99
    s.eat_food(strength_food=1000, strength_drink=1000)
    assert s.store_strength_food <= 100 and s.store_strength_drink <= 100


class TestPetState:
    def test_initial_state(self):
        s = PetState()
        assert s.strength == 100.0
        assert s.feeling == 80.0
        assert s.mode == Mode.NORMAL

    def test_feed(self):
        s = PetState()
        s.feed(strength=10, feeling=5)
        assert s.strength == 100.0  # 初始 100 + 10 = 110，裁剪到 100
        assert s.feeling == 85.0    # 初始 80 + 5 = 85，未超过 100

    def test_feed_clamp(self):
        s = PetState()
        s.feed(strength=200)
        assert s.strength == 100.0  # 裁剪到 100

    def test_feed_negative_clamp(self):
        s = PetState()
        s.feed(strength=-200)
        assert s.strength == 0.0  # 裁剪到 0

    def test_tick_decay(self):
        s = PetState()
        s.tick(dt_seconds=60.0)
        assert s.strength < 100.0  # 体力应该衰减

    def test_tick_sleeping_regen(self):
        s = PetState()
        s.strength = 50.0
        s.tick(dt_seconds=60.0, sleeping=True)
        assert s.strength > 50.0  # 睡觉应该回复

    def test_night_mode(self):
        s = PetState()
        s.tick(dt_seconds=60.0, is_night=True)
        # 夜间衰减更快
        assert s.strength < 100.0

    def test_level_up(self):
        s = PetState()
        s.exp = 0
        s.level = 1
        s.feed(exp=10000)
        assert s.level > 1

    def test_to_dict_from_dict(self):
        s = PetState()
        s.strength = 75.0
        d = s.to_dict()
        s2 = PetState.from_dict(d)
        assert s2.strength == 75.0
        assert s2.mode == s.mode

    def test_from_dict_old_mode(self):
        """兼容旧版 Nomal 拼写"""
        s = PetState.from_dict({"mode": "Nomal"})
        assert s.mode == Mode.NORMAL


class TestCheckin:
    def test_checkin_once_per_day(self):
        s = PetState()
        s.money = 0.0
        ok, reward = s.daily_checkin(100.0)
        assert ok is True
        assert reward == 100.0
        assert s.money == 100.0
        assert s.has_checked_in_today() is True
        ok2, reward2 = s.daily_checkin(100.0)
        assert ok2 is False
        assert reward2 == 0.0
        assert s.money == 100.0

    def test_checkin_resets_next_day(self):
        s = PetState()
        s.checkin_date = "2000-01-01"
        assert s.has_checked_in_today() is False
        ok, _ = s.daily_checkin(100.0)
        assert ok is True

    def test_checkin_persisted(self):
        s = PetState()
        s.daily_checkin(100.0)
        s2 = PetState.from_dict(s.to_dict())
        assert s2.checkin_date == s.checkin_date


class TestGameReward:
    def test_daily_cap(self):
        s = PetState()
        s.money = 0.0
        total = 0.0
        for _ in range(6):
            total += s.add_game_reward(20)
        assert total == 100.0
        assert s.money == 100.0
        assert s.game_coin_remaining() == 0.0
        assert s.add_game_reward(20) == 0.0

    def test_partial_reward_when_near_cap(self):
        s = PetState()
        s.game_coin_daily_cap = 100.0
        s.add_game_reward(90)
        assert s.add_game_reward(20) == 10.0
        assert s.game_coin_remaining() == 0.0

    def test_resets_next_day(self):
        s = PetState()
        s.add_game_reward(100)
        s.game_coin_date = "2000-01-01"
        s.game_coin_count = 100.0
        assert s.game_coin_remaining() == 100.0
        assert s.add_game_reward(20) == 20.0

    def test_persisted(self):
        s = PetState()
        s.add_game_reward(40)
        s2 = PetState.from_dict(s.to_dict())
        assert s2.game_coin_count == 40.0
        assert s2.game_coin_date == s.game_coin_date
