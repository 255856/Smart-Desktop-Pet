"""云端语音协议、参考音频复用和设置隔离；不调用真实接口。"""
import asyncio
import base64
import io
import json
import wave
from pathlib import Path
from unittest.mock import Mock

import httpx
import pytest

from app.core.configuration.config import Config, VoiceProfile
from app.core.configuration.pet_settings import SettingsService
from app.core.configuration.settings_store import SettingsStore
from app.modules.voice.cloud_tts import CloudTTS, build_cloud_tts
from app.modules.voice.service import voice_character


def wav_bytes():
    stream = io.BytesIO()
    with wave.open(stream, "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(24000)
        audio.writeframes(b"\0\0" * 2400)
    return stream.getvalue()


def cloud(tmp_path, **kwargs):
    defaults = dict(protocol="xiaomi", api_key="tts-secret", base_url="https://speech.example.test/v1",
                    model="mimo-v2.5-tts", auth="api-key", root=tmp_path, cache_dir=tmp_path / "cache")
    return CloudTTS(**(defaults | kwargs))


def mock_api(monkeypatch, handler):
    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original(
        **kwargs, transport=httpx.MockTransport(handler)))


@pytest.mark.parametrize("protocol,auth", [("xiaomi", "api-key"), ("xiaomi", "bearer"), ("openai", "bearer")])
def test_cloud_contract_and_auth_are_separate_from_chat(tmp_path, monkeypatch, protocol, auth):
    audio = wav_bytes()
    calls = []

    def respond(request):
        calls.append(request)
        data = json.loads(request.content)
        assert data["model"] == "test-speech-model"
        if protocol == "xiaomi":
            assert request.url.path == "/v1/chat/completions"
            assert data["messages"][-1] == {"role": "assistant", "content": "你好。"}
            assert data["audio"]["format"] == "wav"
            return httpx.Response(200, json={"choices": [{"message": {
                "audio": {"data": base64.b64encode(audio).decode()}}}]})
        assert request.url.path == "/v1/audio/speech"
        assert data["input"] == "你好。"
        assert data["response_format"] == "wav"
        return httpx.Response(200, content=audio)

    mock_api(monkeypatch, respond)
    tts = cloud(tmp_path, protocol=protocol, auth=auth, model="test-speech-model")
    path = tmp_path / "result.wav"
    asyncio.run(tts._synthesize("你好。", path))
    assert path.read_bytes() == audio
    request = calls[0]
    assert request.headers.get("api-key") == ("tts-secret" if auth == "api-key" else None)
    assert request.headers.get("authorization") == ("Bearer tts-secret" if auth == "bearer" else None)


def test_clone_reuses_profile_and_invalidates_cache_when_reference_changes(tmp_path, monkeypatch):
    sample = tmp_path / "voice.wav"
    sample.write_bytes(wav_bytes())
    tts = cloud(tmp_path, model="mimo-v2.5-tts-voiceclone", ref_audio="voice.wav")
    tag = tts._voice_tag()

    def respond(request):
        payload = json.loads(request.content)
        ref = payload["audio"]["voice"]
        assert ref.startswith("data:audio/wav;base64,")
        assert base64.b64decode(ref.split(",", 1)[1]) == sample.read_bytes()
        return httpx.Response(200, json={"choices": [{"message": {"audio": {
            "data": base64.b64encode(wav_bytes()).decode()}}}]})

    mock_api(monkeypatch, respond)
    profile = VoiceProfile(name="大肥鱼", ref_audio=str(sample))
    asyncio.run(tts._synthesize("一句话", tmp_path / "result.wav", profile=profile))
    sample.write_bytes(wav_bytes() + b"changed")
    assert tag != tts._voice_tag()
    assert tts._voice_tag() != cloud(tmp_path, model="another-model")._voice_tag()


def test_clone_style_does_not_drift_with_emotion_prosody(tmp_path, monkeypatch):
    sample = tmp_path / "ref.wav"
    sample.write_bytes(wav_bytes())
    payloads = []
    def respond(request):
        payloads.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"audio": {
            "data": base64.b64encode(wav_bytes()).decode()}}}]})
    mock_api(monkeypatch, respond)
    tts = cloud(tmp_path, model="mimo-v2.5-tts-voiceclone", ref_audio=str(sample), instruction="自然轻快")
    for prosody in ({}, {"rate": "+20%", "pitch": "+8Hz"}):
        asyncio.run(tts._synthesize("你好", tmp_path / "out.wav", prosody=prosody))
    assert payloads[0] == payloads[1]


def test_clone_mcp_reuses_preview_cache_across_repeated_messages(tmp_path, monkeypatch):
    from app.infra.mcp import voice_server as vs
    from app.modules.voice import service
    monkeypatch.setattr(service, "app_root", lambda: tmp_path)
    monkeypatch.setattr(vs, "PROJECT_ROOT", tmp_path)
    (tmp_path / "ref.wav").write_bytes(wav_bytes())
    SettingsStore(tmp_path / "settings.json").set_many({
        "tts_engine": "xiaomi", "xiaomi_api_key": "tts-secret",
        "xiaomi_model": "mimo-v2.5-tts-voiceclone", "xiaomi_ref_audio": "ref.wav"})
    output = tmp_path / "out"
    output.mkdir()
    monkeypatch.setattr(vs, "_out_dir", lambda cfg: output)
    monkeypatch.setattr(vs, "_cfg", lambda: {})
    workers, requests = [], []
    monkeypatch.setattr(vs, "_start_job", lambda cfg, kind, tool, worker, **kw: workers.append(worker))
    def respond(request):
        requests.append(request)
        return httpx.Response(200, json={"choices": [{"message": {"audio": {
            "data": base64.b64encode(wav_bytes()).decode()}}}]})
    mock_api(monkeypatch, respond)
    tts = build_cloud_tts(voice_character(tmp_path), tmp_path)
    assert tts.prepare("你好")
    monkeypatch.setattr(tts, "_play", lambda path: None)
    tts._speak_blocking("你好", prosody={"rate": "+20%", "pitch": "+8Hz"})
    for _ in range(2):
        assert "已经受理" in str(vs.handle_speak({"text": "你好", "emotion": "happy"}))
        ok, artifact = workers[-1]()
        assert ok and Path(artifact["path"]).read_bytes() == wav_bytes()
    assert len(requests) == 1


def test_voice_design_uses_description_without_preset_voice(tmp_path, monkeypatch):
    def respond(request):
        payload = json.loads(request.content)
        assert payload["messages"][0]["content"] == "年轻活泼的女声"
        assert payload["audio"] == {"format": "wav"}
        return httpx.Response(200, json={"choices": [{"message": {"audio": {
            "data": base64.b64encode(wav_bytes()).decode()}}}]})

    mock_api(monkeypatch, respond)
    tts = cloud(tmp_path, model="mimo-v2.5-tts-voicedesign", instruction="年轻活泼的女声")
    asyncio.run(tts._synthesize("你好", tmp_path / "result.wav"))


def test_current_profile_preview_and_default_use_the_same_custom_reference(tmp_path):
    character = Config().character
    character.tts_engine = "xiaomi"
    character.xiaomi_api_key = "tts-secret"
    character.xiaomi_model = "mimo-v2.5-tts-voiceclone"
    character.xiaomi_ref_audio = "custom.wav"
    character.voices = [VoiceProfile(name="大肥鱼", ref_audio="original.wav"),
                        VoiceProfile(name="另一个音色", ref_audio="another.wav")]
    character.current_voice = "大肥鱼"
    tts = build_cloud_tts(character, tmp_path)
    current, other = character.voices
    assert tts._reference(current) == tts._reference(None) == tmp_path / "custom.wav"
    assert tts._profile_tag(current) == tts._voice_tag()
    assert tts._reference(other) == tmp_path / "another.wav"
    character.xiaomi_ref_audio = ""
    assert build_cloud_tts(character, tmp_path)._reference(current) == tmp_path / "original.wav"


def test_explicit_preview_works_with_auto_read_off_and_respects_service_switch(tmp_path, monkeypatch):
    tts = cloud(tmp_path)
    played = []
    monkeypatch.setattr(tts, "_speak_blocking", lambda text, *args: played.append(text))
    tts.set_enabled(False)
    assert tts.preview("试听这句话")
    tts._speak_queue.join()
    assert played == ["试听这句话"]
    assert not tts.enabled
    tts.set_service_enabled(False)
    assert not tts.preview("不应播放")
    assert played == ["试听这句话"]


@pytest.mark.parametrize("kind", ["missing", "oversized", "format"])
def test_bad_clone_reference_never_sends_request(tmp_path, monkeypatch, kind):
    path = tmp_path / ("sample.flac" if kind == "format" else "sample.wav")
    if kind == "oversized":
        with path.open("wb") as stream:
            stream.truncate(8 * 1024 * 1024)
    elif kind == "format":
        path.write_bytes(b"reference")
    forbidden = Mock(side_effect=AssertionError("无效参考音频不能上传"))
    monkeypatch.setattr(httpx, "AsyncClient", forbidden)
    tts = cloud(tmp_path, model="mimo-v2.5-tts-voiceclone", ref_audio=str(path))
    with pytest.raises(ValueError):
        asyncio.run(tts._synthesize("你好", tmp_path / "result.wav"))
    forbidden.assert_not_called()


@pytest.mark.parametrize("status", [401, 403, 429, 500])
def test_api_error_does_not_leak_headers_or_provider_body(tmp_path, monkeypatch, status):
    mock_api(monkeypatch, lambda request: httpx.Response(status, text="tts-secret private-reference"))
    with pytest.raises(RuntimeError) as error:
        asyncio.run(cloud(tmp_path)._synthesize("你好", tmp_path / "result.wav"))
    assert str(status) in str(error.value)
    assert "tts-secret" not in str(error.value)
    assert "private-reference" not in str(error.value)
    assert not (tmp_path / "result.wav").exists()


def test_invalid_audio_and_disabled_service_do_not_produce_cache(tmp_path, monkeypatch):
    mock_api(monkeypatch, lambda request: httpx.Response(200, json={"choices": []}))
    tts = cloud(tmp_path)
    with pytest.raises(RuntimeError, match="有效 WAV"):
        asyncio.run(tts._synthesize("你好", tmp_path / "result.wav"))
    tts.set_service_enabled(False)
    with pytest.raises(RuntimeError, match="已关闭"):
        asyncio.run(tts._synthesize("你好", tmp_path / "result.wav"))
    assert not (tmp_path / "result.wav").exists()


def test_voice_character_ignores_desktop_input_and_wake_settings(tmp_path):
    store = SettingsStore(tmp_path / "settings.json")
    store.set_many({"wake_word_enabled": False, "wake_words": "你好小汐",
                    "voice_input_enabled": True, "read_voice_replies": True,
                    "tts_enabled": False, "tts_voice": "test-voice"})
    character = voice_character(tmp_path)
    assert character.tts_enabled is False
    assert character.tts_voice == "test-voice"
    assert not hasattr(character, "wake_word_enabled")
    assert store.get("voice_input_enabled") is True


def test_provider_settings_survive_switching_and_mask_secrets(tmp_path):
    store = SettingsStore(tmp_path / "settings.json")
    svc = SettingsService(store, cfg=Config(), project_root=tmp_path)
    assert svc.update({"tts_engine": "xiaomi", "xiaomi_api_key": "xiaomi-test-secret",
                       "xiaomi_model": "mimo-v2.5-tts-voiceclone", "xiaomi_ref_audio": "voice.wav"})["ok"]
    assert svc.update({"tts_engine": "openai", "openai_tts_api_key": "openai-test-secret"})["ok"]
    assert svc.update({"tts_engine": "xiaomi", "xiaomi_api_key": ""})["ok"]
    values = svc.values()
    assert values["xiaomi_api_key"] != "xiaomi-test-secret"
    assert svc.secret_value("xiaomi_api_key") == "xiaomi-test-secret"
    assert svc.secret_value("openai_tts_api_key") == "openai-test-secret"
    character = voice_character(tmp_path)
    assert character.tts_engine == "xiaomi"
    assert character.xiaomi_model == "mimo-v2.5-tts-voiceclone"
    svc.reset_defaults()
    assert svc.secret_value("xiaomi_api_key") == "xiaomi-test-secret"


def test_main_builds_cloud_without_local_models(qapp, tmp_path, monkeypatch):
    import subprocess
    from app.main import _build_tts

    cfg = Config()
    store = SettingsStore(tmp_path / "settings.json")
    store.set_many({"tts_engine": "xiaomi", "xiaomi_api_key": "tts-secret",
                    "xiaomi_model": "mimo-v2.5-tts-voiceclone", "xiaomi_ref_audio": "voice.wav"})
    forbidden = Mock(side_effect=AssertionError("不能启动本地模型或请求接口"))
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(httpx, "AsyncClient", forbidden)
    tts = _build_tts(cfg, tmp_path)
    assert isinstance(tts, CloudTTS)
    assert tts.cloning
    assert tts.ref_audio == "voice.wav"
    forbidden.assert_not_called()


def test_hot_switch_updates_an_open_chat_window(qapp, tmp_path, monkeypatch):
    from types import SimpleNamespace
    from app.core.qt.qt_compat import QObject
    from app.ui.ui_controller import UIController
    from app import main

    ui = UIController.__new__(UIController)
    QObject.__init__(ui)
    ui.cfg = Config()
    ui.cfg.character.tts_engine = "xiaomi"
    ui.root = tmp_path
    old = Mock()
    new = cloud(tmp_path)
    ui.tts = old
    ui._chat_window = SimpleNamespace(tts=old)
    ui._setup_lipsync = Mock()
    monkeypatch.setattr(main, "_build_tts", lambda cfg, root: new)
    ui._rebuild_tts_blocking()
    assert ui._tts_rebuild["state"] == "ok"
    assert ui.tts is new and ui._chat_window.tts is new
    old.set_service_enabled.assert_called_once_with(False)
    ui._setup_lipsync.assert_called_once()


def test_mcp_speak_uses_cloud_and_keeps_voice_job_contract(tmp_path, monkeypatch):
    from app.infra.mcp import voice_server as vs
    from app.modules.voice import service

    monkeypatch.setattr(service, "app_root", lambda: tmp_path)
    monkeypatch.setattr(vs, "PROJECT_ROOT", tmp_path)
    SettingsStore(tmp_path / "settings.json").set_many({"tts_engine": "xiaomi", "xiaomi_api_key": "tts-secret"})
    output = tmp_path / "output"
    output.mkdir()
    monkeypatch.setattr(vs, "_out_dir", lambda cfg: output)
    monkeypatch.setattr(vs, "_cfg", lambda: {})
    jobs = []
    monkeypatch.setattr(vs, "_start_job", lambda cfg, kind, tool, worker, **kw: jobs.append(worker))
    monkeypatch.setattr(vs, "_resolve_ref", Mock(side_effect=AssertionError("云端不能走本地合成")))
    mock_api(monkeypatch, lambda request: httpx.Response(200, json={"choices": [{"message": {
        "audio": {"data": base64.b64encode(wav_bytes()).decode()}}}]}))
    response = vs.handle_speak({"text": "你好"})
    assert "已经受理" in str(response)
    ok, result = jobs[0]()
    assert ok and result["duration"] > 0
    assert result["path"].endswith(".wav")


def test_mcp_minimax_does_not_treat_voice_history_as_disposable_cache(tmp_path, monkeypatch):
    import os
    from app.infra.mcp import voice_server as vs
    from app.modules.voice import service

    monkeypatch.setattr(service, "app_root", lambda: tmp_path)
    monkeypatch.setattr(vs, "PROJECT_ROOT", tmp_path)
    SettingsStore(tmp_path / "settings.json").set_many({
        "tts_engine": "minimax", "minimax_api_key": "tts-secret"})
    output = tmp_path / "voice_out"
    output.mkdir()
    history = output / "old-message.mp3"
    history.write_bytes(b"saved voice message")
    os.utime(history, (1, 1))
    monkeypatch.setattr(vs, "_out_dir", lambda cfg: output)
    monkeypatch.setattr(vs, "_cfg", lambda: {})
    monkeypatch.setattr(vs, "_start_job", Mock())
    assert "已经受理" in str(vs.handle_speak({"text": "你好"}))
    assert history.read_bytes() == b"saved voice message"
