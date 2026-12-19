"""只用合成像素与模拟模型。"""
from types import SimpleNamespace

import pytest

from app.agents.tools import _desktop_vision as vision, _multimodal
from app.infra.desktop_plan import DesktopPlan, Stop, Window, current_plan, validate
from app.infra import windows_desktop as win

APP = Window(2, 101, "练习", "demo.exe", 1)
STEP = dict(window="练习", action="vision", target="放大镜")


@pytest.fixture
def config(monkeypatch):
    cfg = dict(base_url="http://127.0.0.1:9000/v1", model="test-image", enabled=True)
    monkeypatch.setattr(_multimodal, "_CONFIG", {"multimodal": {"desktop_vision": cfg}})
    monkeypatch.setattr(_multimodal, "_CONFIG_PATH", None)
    return cfg


def test_scope_endpoint_and_preview(config, qapp):
    from app.ui.chat_window.confirm_dialog import _DangerConfirmDialog, confirmation_text
    from app.infra.desktop_plan import VisionChoice
    validate([STEP])
    for steps in ([STEP, STEP], [dict(STEP, target="支付")], [dict(STEP, ocr=True)]):
        with pytest.raises(Stop):
            validate(steps)
    config.update(enabled=False)
    with pytest.raises(Stop):
        vision.configured_vision()
    config.update(enabled=True, base_url="http://example.org/", api_key="not-a-real-key")
    with pytest.raises(Stop):
        vision.configured_vision()
    config.update(base_url="https://example.org/v1")
    ep = vision.configured_vision()
    token = current_plan.set(DesktopPlan((), {"练习": APP}, vision=ep))
    try:
        text = confirmation_text("desktop_control", {"steps": [STEP]})
        assert all(t in text for t in ("外部服务", "example.org", "放大镜", "练习", "聊天模型"))
        assert "not-a-real-key" not in text
        dialog = _DangerConfirmDialog("desktop_control", text)
        assert not hasattr(dialog, "navigation")
        dialog._yes_btn.click()
        assert isinstance(dialog.choice, VisionChoice)
    finally:
        current_plan.reset(token)


def test_only_bound_frame_to_frozen_endpoint(config, monkeypatch):
    from app.agents.llm import provider
    seen = []
    def capture(hwnd):
        assert hwnd == APP.hwnd
        return 20, 20, bytes(1600)
    monkeypatch.setattr(win, "client_pixels", capture)
    monkeypatch.setattr(win, "identity", lambda _: APP)
    monkeypatch.setattr(provider, "complete_sync", lambda cfg, messages, **kw:
                        seen.append(messages[0]["content"]) or SimpleNamespace(text="右上角"))
    endpoint = vision.configured_vision()
    frame = win.vision_frame(APP)
    assert vision.locate_icon(endpoint, "放大镜", frame, lambda: False)["视觉线索"] == "右上角"
    assert seen[0][1]["image_url"]["url"].startswith("data:image/png;base64,")
    config["model"] = "other"
    with pytest.raises(Stop):
        vision.locate_icon(endpoint, "放大镜", frame, lambda: False)
    assert len(seen) == 1
    monkeypatch.setattr(win, "identity", lambda _: None)
    with pytest.raises(Stop):
        win.vision_frame(APP)


@pytest.mark.parametrize("status", [307, 503])
def test_one_image_consent_disallows_redirect_and_retry(config, monkeypatch, status):
    """用合成图片和模拟传输层验证，不启动服务器，不访问网络。"""
    import httpx2 as httpx
    import openai
    assert issubclass(openai.DefaultAsyncHttpxClient, httpx.AsyncClient)
    calls = []

    def respond(self, request):
        calls.append(str(request.url))
        return httpx.Response(status if len(calls) == 1 else 400,
                              headers={"Location": "https://example.org/other"}, json={"error": "fixture"})

    async def async_respond(self, request):
        return respond(self, request)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", respond)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", async_respond)
    endpoint = vision.configured_vision()
    with pytest.raises(Stop, match="视觉定位失败"):
        vision.locate_icon(endpoint, "放大镜", "data:image/png;base64,AA==", lambda: False)
    assert calls == [endpoint.url + "/chat/completions"]
