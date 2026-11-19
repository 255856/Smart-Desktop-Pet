import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.core.configuration.config import CharacterConfig, Config, add_local_voice_profiles, load_config
from app.core.configuration.pet_settings import SettingsService
from app.core.configuration.settings_store import SettingsStore
from app.modules.voice.service import voice_service_enabled


def test_service_switch_defaults_on_and_updates_across_process_reads(tmp_path):
    store = SettingsStore(tmp_path / "settings.json")
    service = SettingsService(store, cfg=Config(), project_root=tmp_path)
    assert service.values()["voice_service_enabled"] is True
    assert voice_service_enabled(tmp_path)
    assert service.update({"voice_service_enabled": False})["ok"]
    assert not voice_service_enabled(tmp_path)
    assert SettingsService(SettingsStore(store.path)).values()["voice_service_enabled"] is False
    service.update({"voice_service_enabled": True})
    assert voice_service_enabled(tmp_path)
    (tmp_path / "config.yaml").write_text("character:\n  voice_service_enabled: false\n", "utf-8")
    assert voice_service_enabled(tmp_path)
    store.path.unlink()
    assert not voice_service_enabled(tmp_path)


@pytest.mark.parametrize("custom_url", [None, "https://tts.example.test/v1"])
def test_minimax_does_not_send_speech_to_chat_provider(qapp, tmp_path, monkeypatch, custom_url):
    from app.main import _build_tts
    from app.modules.voice import minimax_tts

    monkeypatch.chdir(tmp_path)
    cfg = Config()
    cfg.llm.base_url = "https://chat.example.test/v1"
    cfg.character.tts_engine = "minimax"
    cfg.character.minimax_api_key = "tts-test-key"
    cfg.character.minimax_voice_id = "pet_test_voice"
    cfg.character.minimax_samples = "samples"
    if custom_url:
        cfg.character.minimax_base_url = custom_url
    clone = Mock(return_value=False)
    monkeypatch.setattr(minimax_tts, "ensure_voice_cloned", clone)
    tts = _build_tts(cfg, tmp_path)
    expected = custom_url or "https://api.minimax.cn/v1"
    assert tts.base_url == expected
    assert tts.api_key == "tts-test-key"
    assert clone.call_args.args[3] == expected


def test_clone_cli_resolves_directory_and_uses_speech_configuration(tmp_path, monkeypatch, capsys):
    from scripts.voice.clone_voice import main
    from app.modules.voice import minimax_tts

    monkeypatch.delenv("MINIMAX_API_KEY", raising=False)
    cfg = tmp_path / "config.yaml"
    cfg.write_text("character:\n  minimax_api_key: test-key\n"
                   "  minimax_base_url: https://tts.example.test/v1\n"
                   "llm:\n  base_url: https://chat.example.test/v1\n", "utf-8")
    directory = tmp_path / "samples"
    directory.mkdir()
    audio = directory / "voice.wav"
    audio.write_bytes(b"fake-audio")
    clone = Mock()
    monkeypatch.setattr(minimax_tts, "clone_voice", clone)
    assert main(["--config", str(cfg), "--voice-id", "pet", "--samples", str(directory)]) == 0
    assert clone.call_args.args == ("test-key", "pet_clone", [audio.resolve()])
    assert clone.call_args.kwargs["base_url"] == "https://tts.example.test/v1"
    output = capsys.readouterr().out
    assert "minimax_voice_id: pet_clone" in output
    assert "test-key" not in output


def test_local_dafeiyu_profile_uses_transcript_and_keeps_user_override(tmp_path):
    directory = tmp_path / "voice/大肥鱼"
    directory.mkdir(parents=True)
    (directory / "dfy_ref.wav").write_bytes(b"local-reference")
    (directory / "dfy_ref.lab").write_text("什么嘛，这么简单的事情。", "utf-8-sig")
    cfg = load_config(tmp_path / "config.yaml")
    profile = next(v for v in cfg.character.voices if v.name == "大肥鱼")
    assert Path(profile.ref_audio).is_file()
    assert profile.prompt_text == "什么嘛，这么简单的事情。"
    profile.prompt_text = "用户配置"
    add_local_voice_profiles(cfg.character, tmp_path)
    assert len(cfg.character.voices) == 1
    assert cfg.character.voices[0].prompt_text == "用户配置"


@pytest.mark.parametrize("engine", ["gptsovits", "minimax", "edge"])
def test_disabled_service_builds_without_synthesis_or_model_start(qapp, tmp_path, monkeypatch, engine):
    from app.main import _build_tts, start_tts_api_subprocess
    import httpx
    import subprocess

    SettingsStore(tmp_path / "settings.json").set("voice_service_enabled", False)
    forbidden = Mock(side_effect=AssertionError("关闭时不应启动或请求语音服务"))
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(httpx, "get", forbidden)
    cfg = Config(character=CharacterConfig(tts_engine=engine, minimax_samples="samples"))
    tts = _build_tts(cfg, tmp_path)
    tts.speak("不应朗读")
    assert not tts.enabled
    assert not tts.prepare("不应合成")
    assert not tts._speak_worker_started
    assert start_tts_api_subprocess(tmp_path) is None
    forbidden.assert_not_called()


def test_disabled_service_blocks_mcp_and_automatic_recovery(tmp_path, monkeypatch):
    from app.infra.mcp import voice_server
    from app.modules.voice import service

    monkeypatch.setattr(service, "voice_service_enabled", lambda *a, **k: False)
    forbidden = Mock(side_effect=AssertionError("不能启动服务"))
    monkeypatch.setattr(voice_server, "_probe_tts", forbidden)
    monkeypatch.setattr(voice_server.subprocess, "Popen", forbidden)
    for handler, args in [(voice_server.handle_speak, {"text": "你好"}),
                          (voice_server.handle_sing, {"lyrics": "你好"}),
                          (voice_server.handle_cover, {"song": "测试"})]:
        assert "语音服务已关闭" in json.dumps(handler(args), ensure_ascii=False)
    assert voice_server._ensure_tts_running({}) == (False, "语音服务已关闭")
    status = voice_server.voice_status_payload(service_enabled=False)
    assert status["service_enabled"] is False
    assert status["tts"]["detail"] == "语音服务已关闭"
    with pytest.raises(voice_server.JobCancelled, match="语音服务已关闭"):
        voice_server._check_cancelled()
    forbidden.assert_not_called()


def test_avatar_updates_real_chat_configuration_and_persists(qapp, tmp_path):
    from app.core.qt.qt_compat import QObject, QPixmap
    from app.ui.ui_controller import UIController

    image = tmp_path / "assets/avatars/presets/fish.png"
    image.parent.mkdir(parents=True)
    pixmap = QPixmap(8, 8)
    pixmap.fill()
    assert pixmap.save(str(image))
    ui = UIController.__new__(UIController)
    QObject.__init__(ui)
    ui.root = tmp_path
    ui.cfg = Config()
    ui.settings_store = SettingsStore(tmp_path / "settings.json")
    ui._chat_window = SimpleNamespace(set_avatar=Mock())
    UIController._on_bot_avatar_changed(ui, "assets/avatars/presets/fish.png")
    assert ui.cfg.chat.bot_avatar_path == str(image.resolve())
    assert load_config(tmp_path / "config.yaml").chat.bot_avatar_path == str(image.resolve())
    ui._chat_window.set_avatar.assert_called_once_with(image.resolve(), custom=True)
    with pytest.raises(ValueError):
        UIController._on_bot_avatar_changed(ui, "../outside.png")


def test_service_shutdown_clears_queued_speech(tmp_path):
    from app.modules.voice.voice import TTS

    tts = TTS(cache_dir=tmp_path)
    tts._enqueue_speak("排队的朗读", None)
    assert not tts._speak_queue.empty()
    tts.set_service_enabled(False)
    assert tts._speak_queue.empty()
    tts.speak("新的朗读")
    assert tts._speak_queue.empty()


def test_disabling_running_service_skips_rebuild_network_probe(qapp, tmp_path, monkeypatch):
    import httpx
    from app.core.qt.qt_compat import QObject
    from app.ui.ui_controller import UIController
    from app.modules.voice.voice import TTS

    ui = UIController.__new__(UIController)
    QObject.__init__(ui)
    ui.root = tmp_path
    ui.cfg = Config(character=CharacterConfig(tts_engine="gptsovits", voice_service_enabled=False))
    ui.tts = TTS(cache_dir=tmp_path / "cache")
    ui.tts.set_service_enabled(False)
    forbidden = Mock(side_effect=AssertionError("关闭语音时不应探测模型接口"))
    monkeypatch.setattr(httpx, "get", forbidden)
    ui._rebuild_tts_blocking()
    assert not ui.tts.enabled
    assert not ui._on_preview_voice_requested("不应试听")
    assert ui._tts_rebuild["state"] == "ok"
    forbidden.assert_not_called()


def test_disabled_service_blocks_recognition_and_model_warmup():
    import subprocess
    import sys

    subprocess.run([sys.executable, "-c", """
from app.modules.voice.asr import SpeechRecognizer
asr = SpeechRecognizer()
asr.service_enabled_fn = lambda: False
asr.start_recording()
asr.stop_and_recognize()
assert asr._recorder_thread is None
assert asr._stop_event.is_set()
try:
    asr._get_model()
except RuntimeError as exc:
    assert str(exc) == '语音服务已关闭'
else:
    raise AssertionError('关闭后仍在加载模型')
"""], check=True, capture_output=True)


def test_console_disable_voice_saves_once_and_applies_runtime(qapp, tmp_path, monkeypatch):
    from app.ui.ui_controller import UIController
    from app.core.qt.qt_compat import QObject
    from app.core.configuration import settings_store
    import threading

    ui = UIController.__new__(UIController)
    QObject.__init__(ui)
    ui.cfg = Config()
    ui.cfg.character.current_voice = "old-profile"
    ui.cfg.character.tts_engine = "gptsovits"
    ui.cfg.character.gptsovits_ref_audio = "fixture.wav"
    ui.settings_store = SettingsStore(tmp_path / "settings.json")
    ui.settings = SettingsService(ui.settings_store, cfg=ui.cfg, project_root=tmp_path)
    ui.settings.apply_hook = ui._apply_settings_changed
    ui._main_call = lambda fn, *args: fn(*args)
    ui._setting = lambda key, default=None: ui.settings_store.get(key, default)
    ui._chat_window = Mock()
    ui.tts = Mock()
    calls = []
    original = settings_store.replace_file
    def replace(*args):
        calls.append(1)
        return original(*args)
    monkeypatch.setattr(settings_store, "replace_file", replace)
    monkeypatch.setattr(threading.Thread, "start", lambda thread: None)
    result = ui._update_settings({"voice_service_enabled": False, "current_voice": ""})
    assert result["ok"]
    assert len(calls) == 1
    assert not ui.cfg.character.voice_service_enabled
    assert ui.cfg.character.current_voice == ""
    assert ui.cfg.character.tts_engine == "gptsovits"
    assert ui.cfg.character.gptsovits_ref_audio == "fixture.wav"
    ui.tts.set_service_enabled.assert_called_once_with(False)
    ui._chat_window.set_voice_service_enabled.assert_called_once_with(False)


def test_edge_voice_is_updated_before_rebuild(qapp, monkeypatch):
    from app.ui.ui_controller import UIController
    from app.core.qt.qt_compat import QObject
    ui = UIController.__new__(UIController)
    QObject.__init__(ui)
    ui.cfg = Config()
    ui.tts = Mock()
    ui._setting = lambda key, default=None: default
    rebuilt = []
    ui._on_tts_config_changed = lambda *a, **k: rebuilt.append(ui.cfg.character.tts_voice)
    ui._apply_settings_changed({"tts_voice": "zh-CN-YunxiNeural"})
    assert rebuilt == ["zh-CN-YunxiNeural"]
