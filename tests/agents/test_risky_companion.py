"""RiskyToolConfirm 接入 companion_state 单元测试。"""
import asyncio
from app.agents.prompting.hallucination_guard import RiskyToolConfirm, _RISKY_TOOLS
from app.agents.prompting.companion_policy import Decision
from app.modules.pet.state import PetState
from app.agents.tools._risk import IRREVERSIBLE, risk_for_tool


def test_set_companion_state_none_then_state():
    """默认无状态, set_companion_state(PetState) 注入, set_companion_state(None) 清除。"""
    ctrl = RiskyToolConfirm()
    assert ctrl._companion_state is None, "默认应 None"
    ps = PetState()
    ctrl.set_companion_state(ps)
    assert ctrl._companion_state is ps, "应注入 ps"
    ctrl.set_companion_state(None)
    assert ctrl._companion_state is None, "应清除回 None"
    print("[OK] RiskyToolConfirm.set_companion_state: 注入 + 清除")


def test_get_companion_decision_no_state_returns_none():
    """无 state 时返 None = 走旧 fallback (向后兼容)。"""
    ctrl = RiskyToolConfirm()
    assert ctrl._get_companion_decision("lock_screen") is None
    assert ctrl._get_companion_decision("get_current_time") is None
    assert ctrl._get_companion_decision("") is None  # 空 tool_name 返 None
    print("[OK] RiskyToolConfirm: 无 state → None 兼容 fallback")


def test_get_companion_decision_with_state_default_satiety():
    """默认 PetState (feeling=80 sat=100 level=1) + lock_screen:
    HIGH sat+mid mood + LOW level + IRREVERSIBLE → CONFIRM (走 PDF #11 升级拦截)
    """
    ctrl = RiskyToolConfirm()
    ctrl.set_companion_state(PetState())  # default
    d = ctrl._get_companion_decision("lock_screen")
    assert d == Decision.CONFIRM, (
        f"default state + lock_screen 应 CONFIRM. 实际: {d}"
    )
    print("[OK] RiskyToolConfirm: default state + lock_screen → CONFIRM")


def test_get_companion_decision_allows_under_high_mood_high_level():
    """心情好 + 等级高 + 高风险 = PDF #7 ALLOW (主人特权)。"""
    ctrl = RiskyToolConfirm()
    ps = PetState()
    ps.feeling = 90    # HIGH
    ps.level = 18      # HIGH
    ctrl.set_companion_state(ps)
    d = ctrl._get_companion_decision("run_script")  # HIGH
    assert d == Decision.ALLOW, (
        f"心情 HIGH + 等级 HIGH + HIGH risk 应 ALLOW (PDF #7). 实际: {d}"
    )
    print("[OK] RiskyToolConfirm: 心情+等级 HIGH → 主人特权 ALLOW")


def test_get_companion_decision_rejects_under_double_low():
    """sat+mood 都 LOW + 中风险 = paper #10 variant → REFUSE。

    注意: 心情低 + 饿应该是桌宠情绪表达, 不是 technical reject.
    Decision.REFUSE 跟 REJECT 在中间件层都走 sentinel 拦截, 但语义
    不同 (REFUSE 含 "自然语言解释" 的含义)。
    """
    ctrl = RiskyToolConfirm()
    ps = PetState()
    ps.feeling = 25        # LOW
    ps.strength_food = 25  # LOW
    ctrl.set_companion_state(ps)
    d = ctrl._get_companion_decision("edit_file")  # MEDIUM
    assert d == Decision.REFUSE, (
        f"sat+mood LOW + MEDIUM 应 REFUSE (paper #10). 实际: {d}"
    )
    print("[OK] RiskyToolConfirm: sat+mood LOW + MEDIUM → REFUSE")


def test_get_companion_decision_allows_safe_tools_under_double_low():
    """sat+mood 都 LOW 但纯读 (SAFE) 仍 ALLOW (paper #10 variant override)。

    桌宠情绪再差, 纯读不做事, 不挡。这跟"先 git checkout"原理一样。
    """
    ctrl = RiskyToolConfirm()
    ps = PetState()
    ps.feeling = 25
    ps.strength_food = 25
    ctrl.set_companion_state(ps)
    d = ctrl._get_companion_decision("get_current_time")  # SAFE
    assert d == Decision.ALLOW, (
        f"sat+mood LOW 但纯读 SAFE 应 ALLOW. 实际: {d}"
    )
    print("[OK] RiskyToolConfirm: sat+mood LOW 但纯读 → ALLOW")


def test_legacy_fallback_still_works_for_unknown_tool():
    """未知工具 (risk 默认 MEDIUM, 但不在 _RISKY_TOOLS 通常) 走 default fallback。

    验证: companion_state 不影响 lookup_decision 的 fallback (返回 ALLOW for non-risky)。
    """
    ctrl = RiskyToolConfirm()
    ctrl.set_companion_state(PetState())
    # 一个我们没登记的工具: risk_for_tool 默认 MEDIUM, decision 默认 ALLOW
    d = ctrl._get_companion_decision("a_b_random_unknown_tool_xyz")
    assert d == Decision.ALLOW, (
        f"未知工具应 fallback ALLOW. 实际: {d}"
    )
    print("[OK] RiskyToolConfirm: 未知工具 fallback ALLOW (跟旧一致)")


