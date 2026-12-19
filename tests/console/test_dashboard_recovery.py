from fastapi.testclient import TestClient

from app.modules.console import dashboard


def test_vision_share_switch_preserves_dedicated_service_and_hides_keys(tmp_path, monkeypatch):
    import yaml
    dedicated = {"enabled": False, "base_url": "https://vision.example.org", "api_key": "separate-test-key"}
    config = {"llm": {"api_key": "chat-test-key", "model": "test", "base_url": "https://chat.example.org"},
              "multimodal": {"enabled": True, "desktop_vision": dedicated}}
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    monkeypatch.setattr(dashboard, "_project_root", lambda: tmp_path)
    with TestClient(dashboard.create_app(tmp_path / "traces.db")) as client:
        for shared in (True, False):
            changed = client.put("/api/config", json={"multimodal": {"desktop_vision_use_chat": shared}}).json()
            assert changed["ok"]
            response = client.get("/api/config")
            assert "chat-test-key" not in response.text and "separate-test-key" not in response.text
            assert response.json()["edit"]["multimodal"]["desktop_vision_use_chat"] is shared
            saved = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
            assert saved["multimodal"]["desktop_vision"] == dedicated
            assert saved["llm"] == config["llm"]


def test_config_actual_changes_can_be_restored_without_overwriting_newer_edits(tmp_path, monkeypatch):
    path = tmp_path / "config.yaml"
    original = "app:\n  log_level: INFO\n"
    path.write_text(original, encoding="utf-8")
    monkeypatch.setattr(dashboard, "_project_root", lambda: tmp_path)
    with TestClient(dashboard.create_app(tmp_path / "traces.db")) as client:
        changed = client.put("/api/config", json={"app": {"log_level": "DEBUG"}}).json()
        assert changed["ok"] and changed["recovery"]
        assert changed["applied"] == ["app.log_level"]
        restored = client.post("/api/config/restore", json=changed).json()
        assert restored["ok"]
        assert path.read_text(encoding="utf-8") == original
        changed = client.put("/api/config", json={"app": {"log_level": "DEBUG"}}).json()
        path.write_text("app:\n  log_level: WARNING\n", encoding="utf-8")
        conflict = client.post("/api/config/restore", json=changed).json()
        assert not conflict["ok"] and "再次修改" in conflict["error"]
        assert "WARNING" in path.read_text(encoding="utf-8")


def test_diagnostic_card_is_served_and_retry_reports_offline(tmp_path, monkeypatch):
    monkeypatch.setattr(dashboard, "_project_root", lambda: tmp_path)
    monkeypatch.setattr(dashboard, "_voice_payload", lambda **_: {})
    monkeypatch.setattr(dashboard, "_sidecar_status", lambda *_: {})
    with TestClient(dashboard.create_app(tmp_path / "traces.db")) as client:
        html = client.get("/").text
        assert 'aria-label="服务诊断"' in html and 'id="diagnosticsRetry"' in html
        first = client.get("/api/diagnostics").json()
        assert first["items"][0]["state"] == "unavailable"
        assert first["items"][3]["state"] == "unavailable"
