from types import SimpleNamespace

from fastapi.testclient import TestClient

from app.modules.console import dashboard


def test_state_api_requires_maintenance_confirmation_and_reports_failure(tmp_path, monkeypatch):
    calls = []
    def action(name, **params):
        calls.append((name, params))
        if name == "dev_state_read":
            return {"ok": True, "fields": [], "values": {"feeling": 80}}
        return {"ok": False, "error": "状态未修改：桌宠正在执行任务"}
    monkeypatch.setattr(dashboard, "_pet_control", lambda *a, **k: SimpleNamespace(action=action))
    client = TestClient(dashboard.create_app(tmp_path / "data/traces.db"))
    try:
        assert client.get("/api/maintenance/state").json()["values"]["feeling"] == 80
        assert client.post("/api/maintenance/state").status_code == 403
        assert client.post("/api/maintenance/state?maintenance=1").status_code == 400
        assert len(calls) == 1
        result = client.post("/api/maintenance/state?maintenance=1&confirm=edit-state", json={"changes": {"feeling": 90}})
        assert result.status_code == 409
        assert "正在执行任务" in result.json()["detail"]
        assert calls[-1][1]["snapshot"] == {"feeling": 90}
        assert client.post("/api/settings/action", json={"action": "dev_state"}).status_code == 403
    finally:
        client.close()
