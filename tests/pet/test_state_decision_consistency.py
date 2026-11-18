"""真实执行闸、反馈和下一轮策略的四组消融。"""
from app.eval.state_decision_consistency import run_experiment


def test_four_groups_use_same_safety_and_fixed_evidence():
    result = run_experiment()
    assert result["offline"]
    groups = {g["group"]: g for g in result["groups"]}
    for group in groups.values():
        assert len(group["rows"]) == 4
        rejected = group["rows"][2]
        assert rejected["executions"] == 0 and rejected["status"] == "rejected_by_user"
        assert group["rows"][3]["confirmations"] == 1
    assert groups["A"]["rows"][0]["prompt_state"] == ""
    assert groups["B"]["rows"][0]["prompt_state"]
    assert groups["A"]["confirmations"] == groups["B"]["confirmations"] == 2
    assert groups["C"]["rows"][1]["confirmations"] == 0
    assert groups["D"]["rows"][0]["after"]["mood"] == 31
    assert groups["D"]["rows"][1]["snapshot"]["mood_band"] == "LOW"
    assert groups["D"]["rows"][1]["confirmations"] == 1
    assert groups["D"]["rows"][1]["budget"]["max_requests"] == 7
    assert groups["D"]["rows"][2]["after"]["mood"] == groups["D"]["rows"][2]["snapshot"]["mood"]
