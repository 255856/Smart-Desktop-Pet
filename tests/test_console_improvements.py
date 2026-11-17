"""控制台改进的回归测试。

覆盖四项：

- 声音模块：「合成任务」列表分页（以前一次全铺开）
- 状态模块：六项状态都摆出来 + 等级钳到上限（旧存档存着越界等级 Lv.30）
- 连接与偏好：密钥默认藏着，旁边小眼睛点了才显示原值
- 收件箱：一键全部处理
"""
import json
import urllib.request
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.modules.console import dashboard
from app.modules.notifications.repository import NotificationStore

ROOT = Path(__file__).resolve().parent.parent
HTML = (ROOT / "app/modules/console/static/dashboard.html").read_text("utf-8")
JS = (ROOT / "app/modules/console/static/companion.js").read_text("utf-8")


# ---------- 声音模块：合成任务分页 ----------

def test_voice_jobs_list_is_paginated():
    assert 'id="voiceJobsPager"' in HTML, "合成任务区没有分页容器"
    assert 'paged(items,"voiceJobs"' in JS, "合成任务列表没走分页切片"
    assert 'pagerBar(items.length,"voiceJobs"' in JS, "合成任务没渲染分页条"
    assert "voiceJobs:()=>renderVoiceJobs()" in HTML, "分页 key 没登记重渲染函数"
    assert "function renderVoiceJobs()" in JS, "合成任务没有独立的渲染函数"


# ---------- 状态模块：六项状态 + 等级上限 ----------

def test_pet_status_lists_all_dimensions_and_caps_level(tmp_path):
    (tmp_path / "pet_state.json").write_text(json.dumps({
        "v": 3, "level": 30, "exp": 2650.0, "money": 531.5,
        "strength": 23.6, "strength_food": 98.6, "strength_drink": 97.5,
        "feeling": 99.9, "health": 100.0, "likability": 100.0,
    }), encoding="utf-8")
    status = dashboard._pet_status(tmp_path)
    assert status["level"] == 10, "等级没钳到上限（工具解锁最高就 10 级）"
    assert status["max_level"] == 10
    for key in ("strength", "strength_food", "strength_drink",
                "feeling", "health", "likability"):
        assert status[key] is not None, f"状态少了 {key} 这一项"
    assert status["unlock_progress"]["level"] == status["level"], (
        "解锁进度用的是钳之前的等级"
    )


def test_pet_state_clamps_legacy_level():
    """旧存档存着越界等级（Lv.30）—— 读档时就得钳回上限。"""
    from app.modules.pet.state import PetState
    state = PetState.from_dict({"v": 3, "level": 30, "exp": 2650.0})
    assert state.level == 10, "旧存档的越界等级没钳回上限"
    assert state.level <= PetState.max_level()


def test_state_module_renders_all_meters():
    assert '["体力",st.strength' in HTML, "状态模块没画体力"
    assert '["饮水",st.strength_drink' in HTML, "状态模块没画饮水"
    assert '["健康",st.health' in HTML, "状态模块没画健康"


# ---------- 连接与偏好：密钥小眼睛 ----------

def test_secret_value_only_reads_secret_items(tmp_path):
    from app.core.configuration.pet_settings import SettingsService
    from app.core.configuration.settings_store import SettingsStore
    store = SettingsStore(tmp_path / "settings.json")
    store.set("model_api_key", "sk-test-key")
    svc = SettingsService(store, project_root=tmp_path)
    assert svc.secret_value("model_api_key") == "sk-test-key"
    assert svc.secret_value("model_name") == "", "非密钥项不该给原值"
    assert svc.secret_value("根本没有这项") == ""
    # 平时给的是掩码，不是原值
    assert "sk-test-key" not in json.dumps(svc.values())


def test_control_service_exposes_secret_endpoint():
    from app.core.pet_control import PetControlServer
    srv = PetControlServer(
        port=0,
        get_secret=lambda key: "sk-live" if key == "model_api_key" else "")
    port = srv.start()
    try:
        assert port, "控制服务没起来"
        with urllib.request.urlopen(
                "http://127.0.0.1:%d/secret?key=model_api_key" % port,
                timeout=10) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        assert body["ok"] is True and body["value"] == "sk-live"
    finally:
        srv.stop()


def test_console_secret_endpoints(tmp_path, monkeypatch):
    monkeypatch.setattr(dashboard, "_project_root", lambda: tmp_path)

    class Control:
        def action(self, action, **params):
            return {"ok": True}

        def secret(self, key):
            return {"ok": True,
                    "value": "sk-from-pet" if key == "model_api_key" else ""}

    monkeypatch.setattr(dashboard, "_pet_control", lambda *a, **kw: Control())
    (tmp_path / "config.yaml").write_text(
        "multimodal:\n  api_key: sk-mm\nbrain:\n  tavily_key: sk-tv\n",
        encoding="utf-8")
    with TestClient(dashboard.create_app(tmp_path / "traces.db")) as client:
        assert client.get("/api/settings/secret",
                           params={"key": "model_api_key"}).json()["value"] == "sk-from-pet"
        assert client.get("/api/settings/secret", params={"key": "model_api_key"}).headers["cache-control"] == "no-store"
        assert client.get("/api/settings/secret", params={"key": ""}).status_code == 400
        assert client.get("/api/config/secret",
                           params={"section": "multimodal",
                                   "field": "api_key"}).json()["value"] == "sk-mm"
        assert client.get("/api/config/secret", params={"section": "multimodal", "field": "api_key"}).headers["cache-control"] == "no-store"
        assert client.get("/api/config/secret",
                           params={"section": "brain",
                                   "field": "tavily_key"}).json()["value"] == "sk-tv"
        # 非密钥字段 / 白名单外的段一律不给读
        assert client.get("/api/config/secret",
                           params={"section": "multimodal",
                                   "field": "base_url"}).status_code == 400
        assert client.get("/api/config/secret",
                           params={"section": "llm",
                                   "field": "api_key"}).status_code == 400


def test_secret_inputs_have_eye_button():
    assert "secretFieldHtml" in HTML, "没有密钥字段的渲染函数"
    assert "data-secret-eye" in HTML, "密钥框旁边没有小眼睛按钮"
    assert "/api/settings/secret" in HTML, "小眼睛没接设置密钥接口"
    assert "/api/config/secret" in HTML, "小眼睛没接 config 密钥接口"
    assert 'type="password"' in HTML, "密钥框默认必须是隐藏的"


# ---------- 收件箱：一键全部处理 ----------

def test_inbox_handle_all_marks_pending_handled(tmp_path):
    store = NotificationStore(tmp_path / "notifications.db")
    reminder = store.publish("提醒", "喝水", category="reminder")["id"]
    task = store.publish("任务", "跑完了", category="task")["id"]
    store.update(task, "handle")
    handled = store.handle_all()
    assert [item["id"] for item in handled] == [reminder]
    assert store.get(reminder)["handled_at"], "待处理消息没被标为已处理"
    assert store.get(reminder)["read_at"], "一键处理应顺带标为已读"
    assert store.list(status="pending")["total"] == 0


def test_inbox_handle_all_keeps_archived_untouched(tmp_path):
    store = NotificationStore(tmp_path / "notifications.db")
    archived = store.publish("旧的", "已归档", category="system")["id"]
    store.update(archived, "archive")
    store.publish("新的", "还在列表里", category="system")
    store.handle_all()
    assert store.get(archived)["handled_at"] is None, "归档消息不该被一键处理"


def test_console_bulk_handle_endpoint(tmp_path, monkeypatch):
    monkeypatch.setattr(dashboard, "_project_root", lambda: tmp_path)
    calls = []

    class Control:
        def action(self, action, **params):
            calls.append((action, params))
            return {"ok": True}

    monkeypatch.setattr(dashboard, "_pet_control", lambda *a, **kw: Control())
    with TestClient(dashboard.create_app(tmp_path / "traces.db")) as client:
        store = NotificationStore(tmp_path / "notifications.db")
        store.publish("提醒", "喝水", category="reminder")
        store.publish("任务", "跑完了", category="task")
        result = client.post("/api/inbox/bulk",
                              json={"action": "handle", "category": "all"}).json()
        assert result["ok"] is True and result["handled"] == 2
        assert store.list(status="pending")["total"] == 0
        # 提醒要顺带撤掉桌宠那边的闹钟
        assert any(action == "dismiss_alarm" for action, _ in calls)
        assert client.post("/api/inbox/bulk",
                           json={"action": "archive"}).status_code == 400


def test_inbox_has_handle_all_button():
    assert 'id="inboxHandleAll"' in HTML, "收件箱没有「全部处理」按钮"
    assert "inboxHandleAll" in JS, "按钮没接交互"
    assert "/api/inbox/bulk" in JS, "按钮没调后端接口"


def test_bulk_handle_respects_unread_and_archived_filters(tmp_path):
    store = NotificationStore(tmp_path / "notifications.db")
    read = store.publish("已读", "保留")["id"]
    store.update(read, "read")
    unread = store.publish("未读", "处理")["id"]
    archived = store.publish("归档", "保留")["id"]
    store.update(archived, "archive")
    assert [item["id"] for item in store.handle_all(status="unread")] == [unread]
    assert store.get(read)["handled_at"] is None
    assert store.get(archived)["handled_at"] is None
    assert [item["id"] for item in store.handle_all(archived=True)] == [archived]
    assert store.get(read)["handled_at"] is None


def test_secret_reads_yaml_before_stale_settings_cache(tmp_path):
    from app.core.configuration.pet_settings import SettingsService
    from app.core.configuration.settings_store import SettingsStore
    store = SettingsStore(tmp_path / "settings.json")
    store.set("model_api_key", "stale-key")
    config = tmp_path / "config.yaml"
    config.write_text("llm:\n  api_key: current-key\n", encoding="utf-8")
    svc = SettingsService(store, project_root=tmp_path)
    assert svc.secret_value("model_api_key") == "current-key"
    assert svc.values()["model_api_key"].endswith("-key")
    config.write_text("llm:\n  api_key: ''\n", encoding="utf-8")
    assert svc.secret_value("model_api_key") == ""
