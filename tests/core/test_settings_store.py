"""设置文件共享占用、冗余写入与多实例回归。"""
import json

import pytest

from app.core.configuration.settings_store import SettingsStore
from app.core.persistence import recovery


def test_settings_path_stays_fixed_and_merges_other_instances(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    first = SettingsStore("settings.json")
    second = SettingsStore("settings.json")
    first.set("scale", .5)
    other = tmp_path / "elsewhere"
    other.mkdir()
    monkeypatch.chdir(other)
    second.set("voice_service_enabled", False)
    assert json.loads(first.path.read_text("utf-8")) == {"scale": .5, "voice_service_enabled": False}
    assert not (other / "settings.json").exists()


@pytest.mark.parametrize("permanent", [False, True])
def test_windows_replace_retries_or_preserves_old_settings(tmp_path, monkeypatch, permanent):
    store = SettingsStore(tmp_path / "settings.json")
    store.set("voice_service_enabled", True)
    original = recovery.os.replace
    attempts = []
    def occupied(source, target):
        attempts.append(1)
        if permanent or len(attempts) < 3:
            error = PermissionError("file temporarily occupied")
            error.winerror = 5
            raise error
        original(source, target)
    monkeypatch.setattr(recovery.os, "replace", occupied)
    monkeypatch.setattr(recovery.time, "sleep", lambda delay: None)
    if permanent:
        with pytest.raises(PermissionError):
            store.set("voice_service_enabled", False)
    else:
        store.set("voice_service_enabled", False)
    assert store.get("voice_service_enabled") is permanent
    assert json.loads(store.path.read_text("utf-8"))["voice_service_enabled"] is permanent
    assert len(attempts) == (6 if permanent else 3)
    assert not list(tmp_path.glob(".settings-*.json"))


def test_unchanged_value_does_not_replace_file(tmp_path, monkeypatch):
    store = SettingsStore(tmp_path / "settings.json")
    store.set_many({"voice_service_enabled": False, "tts_engine": "edge"})
    def unexpected(*args):
        raise AssertionError("重复设置不应再次替换文件")
    monkeypatch.setattr(recovery.os, "replace", unexpected)
    store.set_many({"voice_service_enabled": False, "tts_engine": "edge"})
