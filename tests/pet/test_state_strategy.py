"""同一快照的量化、防抖持久化与动态提示。"""
from dataclasses import FrozenInstanceError

import pytest

from app.modules.pet.state import PetState
from app.modules.pet.feedback import StateSnapshot
from app.agents.prompting.hallucination_guard import build_state_strategy, grounding_dynamic_prompt
from app.agents.prompting.prompt_layer import build_turn_context


def test_continuous_boundaries_and_two_band_jumps():
    for value, expected in [(32.99, "LOW"), (33, "MID"), (66.99, "MID"), (67, "HIGH")]:
        assert PetState._quantize(value) == expected
    assert PetState._quantize(85, prev="LOW") == "HIGH"
    assert PetState._quantize(15, prev="HIGH") == "LOW"
    state = PetState(feeling=20)
    assert state.quantize()["mood"] == "LOW"
    state.feeling = 35
    assert state.quantize()["mood"] == "LOW"
    state = PetState.from_dict(state.to_dict())
    assert state.quantize()["mood"] == "LOW"
    state.feeling = 40
    assert state.quantize()["mood"] == "MID"
    state.feeling = 80
    assert state.quantize()["mood"] == "HIGH"
    state.feeling = 65
    assert state.quantize()["mood"] == "HIGH"
    state.feeling = 60
    assert state.quantize()["mood"] == "MID"


def test_snapshot_is_immutable_and_prompt_matches_snapshot():
    state = PetState(feeling=20, strength_food=20, level=8, likability=85)
    snap = StateSnapshot.from_state(state)
    state.feeling = 90
    with pytest.raises(FrozenInstanceError):
        snap.mood = 90
    text = build_state_strategy(snap)
    assert "心情 LOW" in text and "等级 HIGH" in text and "0.6" in text
    assert "普通请求照常回答" in text
    assert text in build_turn_context(state=snap)
    req = type("Request", (), {"system_prompt": "固定人设"})()
    before = grounding_dynamic_prompt(req)
    state.feeling = 0
    assert grounding_dynamic_prompt(req) == before
    assert text not in before
    assert build_state_strategy(None) == ""
