"""远程媒体 API 的配置兼容、协议、异常与产物持久化。"""

import base64
import io
import json
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest
import yaml

from app.agents.tools import _multimodal as mm


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    for name in list(mm.os.environ):
        if name.startswith("MULTIMODAL_"):
            monkeypatch.delenv(name)
    previous = (mm._CONFIG, mm._CONFIG_PATH, mm._CONFIG_VERSION)
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    monkeypatch.setattr(mm, "_uploads_dir", lambda: uploads)
    mm.setup_config(
        {
            "multimodal": {
                "enabled": True,
                "provider": "minimax",
                "base_url": "https://api.minimaxi.com/v1",
                "api_key": "test-media-key",
                "image_model": "image-01",
                "video_model": "MiniMax-H3",
                "audio_model": "speech-2.8-hd",
            }
        }
    )
    yield
    mm._CONFIG, mm._CONFIG_PATH, mm._CONFIG_VERSION = previous


@pytest.fixture
def api(monkeypatch):
    calls, responses = [], []

    def urlopen(req, timeout=120):
        calls.append(
            {
                "url": req.full_url,
                "headers": dict(req.header_items()),
                "body": json.loads(req.data) if req.data else None,
                "timeout": timeout,
            }
        )
        result = responses.pop(0)
        if isinstance(result, Exception):
            raise result
        return io.BytesIO(result if isinstance(result, bytes) else json.dumps(result).encode())

    def no_process(*args, **kwargs):
        pytest.fail("远程媒体生成不应启动本地进程")

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(subprocess, "Popen", no_process)
    return calls, responses


def artifact(url):
    return Path(urllib.request.url2pathname(urllib.parse.urlsplit(url).path))


def image_response():
    return {
        "data": {"image_base64": [base64.b64encode(b"image bytes").decode()]},
        "base_resp": {"status_code": 0},
    }


@pytest.mark.parametrize(
    "config",
    [
        {"base_url": "https://api.minimaxi.com/v1", "api_key": "legacy", "image_model": "image-01"},
        {
            "llm": {"base_url": "https://api.minimaxi.com/v1", "api_key": "legacy"},
            "multimodal": {"image_model": "image-01"},
        },
    ],
)
def test_legacy_config_still_generates(config, api):
    calls, responses = api
    mm.setup_config(config)
    responses.append(image_response())
    assert artifact(mm.generate_image("小猫")).read_bytes() == b"image bytes"
    assert calls[0]["url"] == "https://api.minimaxi.com/v1/image_generation"
    assert calls[0]["headers"]["Authorization"] == "Bearer legacy"


def test_independent_config_and_environment_override_chat(monkeypatch):
    config = {
        "llm": {"base_url": "https://chat.example/v1", "api_key": "chat"},
        "multimodal": {"image_model": "image-01"},
    }
    mm.setup_config(config)
    monkeypatch.setenv("MULTIMODAL_BASE_URL", "https://api.minimax.cn/v1")
    monkeypatch.setenv("MULTIMODAL_API_KEY", "environment")
    assert mm._cfg("api_key") == "environment"
    assert mm._cfg("base_url") == "https://api.minimax.cn/v1"
    config["multimodal"].update(base_url="https://api.minimax.io/v1", api_key="dedicated")
    mm.setup_config(config)
    assert mm._cfg("api_key") == "dedicated"
    assert mm._cfg("base_url") == "https://api.minimax.io/v1"


@pytest.mark.parametrize(
    "base", ["https://api.minimax.cn", "https://api.minimax.cn/v1/", "https://api.minimax.cn/v2"]
)
def test_minimax_endpoint_versions(base):
    mm.setup_config({"provider": "minimax", "base_url": base})
    assert mm._build_endpoint_url("image") == "https://api.minimax.cn/v1/image_generation"
    assert mm._build_endpoint_url("video") == "https://api.minimax.cn/v2/video_generation"
    assert mm._build_endpoint_url("audio") == "https://api.minimax.cn/v1/t2a_v2"


def test_explicit_provider_supports_proxy_without_domain_substring():
    mm.setup_config({"provider": "minimax", "base_url": "https://gateway.example/v1"})
    assert mm._endpoint_path("image") == "image_generation"
    mm.setup_config({"base_url": "https://minimax.attacker.example/v1"})
    assert mm._endpoint_path("image") == "images/generations"


@pytest.mark.parametrize(
    "update",
    [
        {"enabled": False},
        {"enabled": "false"},
        {"provider": "comfyui"},
        {"base_url": "http://127.0.0.1:8188"},
    ],
)
def test_disabled_or_local_backend_never_sends_request(update, api):
    mm._CONFIG["multimodal"].update(update)
    assert mm.available_actions() == ()
    with pytest.raises(RuntimeError):
        mm.generate_image("小猫")
    assert api[0] == []


def test_explicit_image_dimensions_and_bad_input(api):
    calls, responses = api
    responses.append(image_response())
    mm.generate_image("小猫", size="1536x1024")
    body = calls[0]["body"]
    assert body["width"] == 1536 and body["height"] == 1024
    assert "size" not in body and "aspect_ratio" not in body
    for kwargs in ({"size": "513x1024"}, {"size": "0x0"}, {"n": 0}):
        with pytest.raises(RuntimeError):
            mm.generate_image("小猫", **kwargs)
    assert len(calls) == 1


def test_configured_aspect_and_openai_image_compatibility(api):
    calls, responses = api
    mm._CONFIG["multimodal"]["aspect_ratio"] = "16:9"
    responses.append(image_response())
    mm.generate_image("小猫")
    assert calls[0]["body"]["aspect_ratio"] == "16:9"
    mm._CONFIG["multimodal"]["provider"] = "openai"
    responses.append({"data": [{"b64_json": base64.b64encode(b"openai").decode()}]})
    assert artifact(mm.generate_image("小猫", size="1024x1024")).read_bytes() == b"openai"
    assert calls[-1]["url"].endswith("/images/generations")
    assert calls[-1]["body"]["size"] == "1024x1024"


def test_video_poll_persists_result_and_keeps_config_snapshot(api, monkeypatch):
    calls, responses = api
    responses.extend(
        [
            {"task_id": "job/1"},
            {"task": {"status": "running"}},
            {"task": {"status": "succeeded", "content": {"url": "https://cdn.example/video.mp4"}}},
        ]
    )
    monkeypatch.setattr(
        mm.time, "sleep", lambda _: mm.setup_config({"provider": "openai", "api_key": "new-key"})
    )
    captured = []
    monkeypatch.setattr(
        mm,
        "_download_to_uploads",
        lambda url, kind: captured.append((url, kind)) or "file:///result.mp4",
    )
    assert mm.generate_video("海浪", duration_seconds=6) == "file:///result.mp4"
    assert calls[0]["url"] == "https://api.minimaxi.com/v2/video_generation"
    assert calls[0]["body"]["resolution"] == "768P"
    assert calls[0]["body"]["content"] == [{"type": "text", "text": "海浪"}]
    assert calls[-1]["url"] == "https://api.minimaxi.com/v2/query/video_generation/job%2F1"
    assert calls[-1]["headers"]["Authorization"] == "Bearer test-media-key"
    assert captured == [("https://cdn.example/video.mp4", "video")]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"resolution": "480p"},
        {"duration_seconds": 0},
        {"duration_seconds": 16},
        {"ratio": "adaptive"},
    ],
)
def test_bad_h3_parameters_do_not_create_paid_tasks(kwargs, api):
    with pytest.raises(RuntimeError):
        mm.generate_video("海浪", **kwargs)
    assert api[0] == []


def test_speech_and_music_protocols(api):
    calls, responses = api
    responses.append({"data": {"audio": b"audio".hex()}, "base_resp": {"status_code": 0}})
    assert artifact(mm.generate_audio("你好")).read_bytes() == b"audio"
    assert calls[0]["body"]["text"] == "你好"
    assert calls[0]["body"]["voice_setting"]["voice_id"] == "female-yujie"
    mm._CONFIG["multimodal"]["audio_model"] = "music-3.0"
    responses.append({"data": {"audio": b"music".hex()}})
    assert artifact(mm.generate_audio("轻快的歌曲")).read_bytes() == b"music"
    assert calls[-1]["url"].endswith("/v1/music_generation")
    assert calls[-1]["body"]["lyrics_optimizer"] is True
    assert "text" not in calls[-1]["body"]


def test_openai_speech_accepts_binary(api):
    calls, responses = api
    mm._CONFIG["multimodal"].update(provider="openai", audio_model="tts-1", audio_voice_id="alloy")
    responses.append(b"mp3 audio")
    assert artifact(mm.generate_audio("你好")).read_bytes() == b"mp3 audio"
    assert calls[0]["url"].endswith("/audio/speech")
    assert calls[0]["body"]["input"] == "你好"
    assert calls[0]["body"]["voice"] == "alloy"


@pytest.mark.parametrize(
    "response",
    [
        {"base_resp": {"status_code": 1004, "status_msg": "login fail"}},
        {"base_resp": {"status_code": 2013, "status_msg": "bad test-media-key"}},
        b"<html>bad endpoint</html>",
        [],
    ],
)
def test_http_200_business_errors_and_invalid_json(response, api):
    api[1].append(response)
    with pytest.raises(RuntimeError) as error:
        mm.generate_image("小猫")
    assert "test-media-key" not in str(error.value)


def test_poll_auth_failure_is_not_retried(api):
    api[1].extend(
        [
            {"task_id": "job1"},
            urllib.error.HTTPError(
                "https://api.minimaxi.com/v2/query/video_generation/job1",
                401,
                "Unauthorized",
                {},
                io.BytesIO(b"bad key"),
            ),
        ]
    )
    with pytest.raises(RuntimeError, match="鉴权失败"):
        mm.generate_video("海浪")
    assert len(api[0]) == 2


def test_updated_file_is_used_without_restart(tmp_path, api):
    path = tmp_path / "config.yaml"
    config = mm._CONFIG
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    mm.setup_config(config, config_path=path)
    assert mm.available_actions() == ("image", "video", "audio")
    config = yaml.safe_load(path.read_text(encoding="utf-8"))
    config["multimodal"].update(api_key="replacement", base_url="https://api.minimax.cn/v1")
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    api[1].append(image_response())
    mm.generate_image("小猫")
    assert api[0][0]["url"] == "https://api.minimax.cn/v1/image_generation"
    assert api[0][0]["headers"]["Authorization"] == "Bearer replacement"
    config["multimodal"]["enabled"] = False
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    with pytest.raises(RuntimeError, match="已关闭"):
        mm.generate_image("小猫")
    assert len(api[0]) == 1


def test_public_media_download_and_partial_cleanup(monkeypatch, tmp_path):
    from app.core.network import public_http

    @contextmanager
    def stream(url, **kwargs):
        yield httpx.Response(200, content=b"video bytes"), url

    monkeypatch.setattr(public_http, "public_stream", stream)
    assert (
        artifact(mm._download_to_uploads("https://cdn.example/video.mp4", "video")).read_bytes()
        == b"video bytes"
    )
    assert not list((tmp_path / "uploads").glob("*.tmp"))
    with pytest.raises(RuntimeError):
        mm._download_to_uploads("data:image/png;base64,!invalid!", "image")
    assert len(list((tmp_path / "uploads").iterdir())) == 1


def test_api_authentication_is_not_forwarded_on_redirect():
    req = mm._api_request(
        "https://api.minimax.cn/v1/image_generation",
        headers=mm._build_headers(),
        data=b"{}",
        method="POST",
    )
    redirected = urllib.request.HTTPRedirectHandler().redirect_request(
        req, None, 302, "Found", {}, "https://other.example/output"
    )
    assert not redirected.has_header("Authorization")


def test_media_menu_refreshes_and_opens_config_page(tmp_path, monkeypatch, qapp):
    from app.core.configuration.config import CharacterConfig, LLMConfig
    from app.agents.tools._core import ToolRegistry
    from app.ui.chat_window import ChatWindow

    config = {
        "multimodal": {
            "enabled": False,
            "provider": "minimax",
            "base_url": "https://api.minimax.cn/v1",
            "api_key": "menu-test-key",
            "image_model": "image-01",
        }
    }
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    registry = ToolRegistry()
    mm.register(registry)
    window = ChatWindow(
        LLMConfig(),
        CharacterConfig(name="测试"),
        str(tmp_path),
        cfg_path=path,
        registry=registry,
        asr_enabled=False,
    )
    opened = []
    monkeypatch.setattr(window, "_open_dashboard", lambda page: opened.append(page))
    try:
        menu = window.media_btn.menu()
        assert [a.text() for a in menu.actions()] == ["配置生成 API…"]
        config["multimodal"]["enabled"] = True
        path.write_text(yaml.safe_dump(config), encoding="utf-8")
        menu.aboutToShow.emit()
        assert [a.text() for a in menu.actions()] == ["生成图片", "", "配置生成 API…"]
        menu.actions()[-1].trigger()
        assert opened == ["config"]
        menu.actions()[0].trigger()
        assert window.input_edit.toPlainText().startswith("/image ")
    finally:
        window.close()


def test_dashboard_round_trip_masks_key_and_preserves_chat(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from app.modules.console import dashboard

    monkeypatch.setattr(dashboard, "_project_root", lambda: tmp_path)
    config = {
        "llm": {"api_key": "private-chat-key", "base_url": "https://chat.example/v1"},
        "multimodal": {"enabled": True, "image_model": "image-01"},
    }
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    with TestClient(dashboard.create_app(tmp_path / "trace.db")) as client:
        before = client.get("/api/config")
        assert "private-chat-key" not in before.text
        assert before.json()["edit"]["multimodal"]["api_key_source"] == "llm"
        changed = client.put(
            "/api/config",
            json={
                "multimodal": {
                    "provider": "minimax",
                    "base_url": "https://api.minimax.cn/v1/",
                    "api_key": "new-media-key",
                    "video_resolution": "768P",
                    "video_timeout_s": 600,
                }
            },
        )
        assert changed.json()["ok"] and changed.json()["restart"] == []
        assert "new-media-key" not in changed.text
        assert changed.json()["config"]["edit"]["multimodal"]["api_key_source"] == "multimodal"
        unchanged = client.put(
            "/api/config", json={"multimodal": {"api_key": "", "image_model": "image-01-live"}}
        )
        assert unchanged.json()["ok"]
        saved = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert saved["llm"] == config["llm"]
        assert saved["multimodal"]["api_key"] == "new-media-key"
        assert saved["multimodal"]["base_url"] == "https://api.minimax.cn/v1"


@pytest.mark.parametrize(
    "field,value",
    [
        ("base_url", "file:///private"),
        ("base_url", "https://user:secret@example.com"),
        ("provider", "comfyui"),
        ("video_timeout_s", 0),
    ],
)
def test_dashboard_rejects_invalid_api_configuration(field, value):
    from app.modules.console.dashboard import _apply_config_update

    sections, applied, rejected, _ = _apply_config_update({"multimodal": {field: value}})
    assert sections == {} and applied == [] and rejected == ["multimodal." + field]
