# -*- coding: utf-8 -*-
"""开发者模式：手改桌宠状态验决策。

开发者开关仍由设置管理；维护状态修改须确认并在空闲时由主线程写盘，
成功后才同步内存、状态通知与下一轮工具等级。
"""

from tests.support.console import console_source
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


# ── 开发者模式开关 ─────────────────────────────────────────────────────────
def test_developer_mode_is_a_setting():
    """开发者模式是一个设置项（控制台能勾）。"""
    from app.core.configuration.pet_settings import SETTING_SCHEMA
    spec = SETTING_SCHEMA.get("developer_mode")
    assert spec is not None, "开发者模式不在设置项清单里"
    assert spec["type"] == "bool"
    assert spec["group"] == "行为"


def test_developer_mode_persists(tmp_path):
    """勾了要能保持（重启别又关掉）。"""
    from app.core.configuration.pet_settings import SettingsService
    from app.core.configuration.settings_store import SettingsStore
    store = SettingsStore(tmp_path / "settings.json")
    svc = SettingsService(store)
    svc.update({"developer_mode": True})
    assert store.get("developer_mode") is True


def test_developer_mode_change_is_applied(tmp_path):
    """改了设置 → 主程序要知道（开发者模式是主程序的运行时状态）。"""
    from app.core.configuration.pet_settings import SettingsService
    from app.core.configuration.settings_store import SettingsStore
    store = SettingsStore(tmp_path / "settings.json")
    svc = SettingsService(store)
    applied = []
    svc.apply_hook = lambda values: applied.append(dict(values))
    svc.update({"developer_mode": True})
    assert applied == [{"developer_mode": True}]


# ── 手改状态（dev_state 动作） ───────────────────────────────────────────
def _ctrl_with_state(tmp_path):
    """使用真实状态与临时存档，不启动桌宠或读取用户数据。"""
    from app.ui.ui_controller import UIController
    from app.modules.pet.state import PetState
    from app.core.persistence.save import SaveStore
    from app.modules.chat.runtime_service import ChatRuntimeService
    from types import SimpleNamespace

    class _Ctrl(UIController):
        def __init__(self):  # noqa: D107 - 只借方法，不跑 Qt 初始化
            from app.core.qt.qt_compat import QObject
            QObject.__init__(self)
            self.developer_mode = False
            self.state = PetState()
            store = SaveStore(tmp_path / "pet_state.json")
            store.set_state(self.state)
            self.state_mgr = SimpleNamespace(save_store=store)
            self.runtime_service = ChatRuntimeService()
            self.brain = None
            self._chat_window = None
    return _Ctrl()


def test_dev_state_action_reaches_the_state(qapp, tmp_path):
    """控制台推一组状态数值 → PetState 真被改了。"""
    import json
    from app.core.configuration.companion_config import companion_config
    ctrl = _ctrl_with_state(tmp_path)
    observed = []
    ctrl.state.on_change = lambda: observed.append(ctrl.state.level)
    result = ctrl._control_action("dev_state", {
        "confirm": "edit-state", "snapshot": {"feeling": 95, "strength_food": 30, "level": 8}})
    assert result["ok"] is True
    assert ctrl.state.feeling == 95
    assert ctrl.state.strength_food == 30
    assert ctrl.state.level == 8
    assert ctrl.state.exp == companion_config.leveling.threshold(8)
    assert observed == [8]
    saved = json.loads((tmp_path / "pet_state.json").read_text("utf-8"))
    assert saved["level"] == 8 and saved["version"] == ctrl.state.version


@pytest.mark.parametrize("changes", [{"level": 12}, {"feeling": -1}, {"feeling": float("nan")},
    {"health": True}, {"on_change": 1}, {"exp": 1000, "level": 1}])
def test_invalid_state_does_not_change_memory_or_disk(qapp, tmp_path, changes):
    ctrl = _ctrl_with_state(tmp_path)
    before = ctrl.state.to_dict()
    result = ctrl._control_action("dev_state", {"confirm": "edit-state", "snapshot": changes})
    assert not result["ok"]
    assert ctrl.state.to_dict() == before
    assert not (tmp_path / "pet_state.json").exists()


def test_state_change_requires_confirmation_idle_runtime_and_successful_save(qapp, tmp_path, monkeypatch):
    ctrl = _ctrl_with_state(tmp_path)
    params = {"snapshot": {"feeling": 10}}
    assert not ctrl._control_action("dev_state", params)["ok"]
    params["confirm"] = "edit-state"
    ctrl.runtime_service._active_threads.add("test")
    assert not ctrl._control_action("dev_state", params)["ok"]
    ctrl.runtime_service._active_threads.clear()
    def fail(*args):
        raise PermissionError("locked")
    monkeypatch.setattr(ctrl.state_mgr.save_store, "write_sync", fail)
    assert not ctrl._control_action("dev_state", params)["ok"]
    assert ctrl.state.feeling == 80


def test_dev_state_action_without_snapshot_fails(qapp, tmp_path):
    """没给快照要报错（别静默成功）。"""
    ctrl = _ctrl_with_state(tmp_path)
    result = ctrl._control_action("dev_state", {})
    assert result["ok"] is False
    assert "状态快照" in result["error"]


def test_unknown_action_is_reported(qapp, tmp_path):
    """不认识的要说清楚，别装成功。"""
    ctrl = _ctrl_with_state(tmp_path)
    result = ctrl._control_action("没有这个动作", {})
    assert result["ok"] is False
    assert "未知动作" in result["error"]


def test_dashboard_exposes_dev_state_action():
    """状态修改通过维护入口、两次确认和专用弹窗发送。"""
    src = console_source()
    assert "/api/maintenance/state" in src
    assert 'id="stateEditor"' in src
    ctrl_src = (ROOT / "app" / "ui" / "ui_controller.py").read_text(encoding="utf-8")
    assert "dev_state" in ctrl_src, "主程序不认 dev_state 动作"
