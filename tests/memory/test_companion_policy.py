"""需求独立定义的四维状态×五档风险权限表。"""
from itertools import product
from types import SimpleNamespace

from app.agents.prompting.companion_policy import evaluate_tool, build_budget_policy
from app.modules.pet.state import PetState
from app.modules.pet.feedback import StateSnapshot


def test_independent_permission_matrix_and_base_denial():
    tools = ["calculate", "open_app", "set_volume", "run_script", "lock_screen"]
    for mood, satiety, favor, level in product((15, 50, 85), (15, 50, 85), (15, 50, 85), (1, 6, 9)):
        snapshot = StateSnapshot.from_state(PetState(feeling=mood, strength_food=satiety,
                                                   likability=favor, level=level))
        expected = ["ALLOW", "ALLOW", "ALLOW", "CONFIRM", "CONFIRM"]
        if mood < 33 and satiety < 33:
            expected[2] = "REFUSE"
        elif min(mood, satiety, favor) < 33:
            expected[2] = "CONFIRM"
        if mood < 33 or level < 5:
            expected[4] = "REJECT"
        assert [evaluate_tool(snapshot, tool).decision for tool in tools] == expected
        for tool in tools:
            assert evaluate_tool(snapshot, tool, "REJECT").decision == "REJECT"
            assert evaluate_tool(snapshot, tool, "CONFIRM").decision != "ALLOW"
    assert evaluate_tool(snapshot, "remember_fact", "REJECT").decision == "REJECT"


def test_budget_scaling_and_hard_zero():
    limits = SimpleNamespace(max_requests=12, max_tool_calls=20, tool_budget_seconds=120, max_subtasks=5)
    for state, factor in [(PetState(level=9, feeling=70, strength_food=80), 1),
                          (PetState(level=1, feeling=70, strength_food=80), .8),
                          (PetState(level=9, feeling=10, strength_food=80), .6)]:
        policy = build_budget_policy(StateSnapshot.from_state(state), limits)
        assert policy.factor == factor
        assert policy.max_requests == int(12*factor)
        assert policy.max_tool_calls == int(20*factor)
        assert policy.tool_budget_seconds == 120*factor
    zero = SimpleNamespace(max_requests=0, max_tool_calls=0, tool_budget_seconds=0, max_subtasks=0)
    policy = build_budget_policy(StateSnapshot.from_state(PetState()), zero)
    assert policy.max_requests == policy.max_tool_calls == policy.max_subtasks == policy.tool_budget_seconds == 0
    limits.max_requests = 1
    assert build_budget_policy(StateSnapshot.from_state(PetState(level=1)), limits).max_requests == 1
