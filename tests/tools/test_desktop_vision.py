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


def test_explicit_share_never_combines_chat_credentials_and_external_vision_url(config, monkeypatch):
    from app.modules.console.dashboard import _apply_config_update
    mm = _multimodal._CONFIG["multimodal"]
    llm = dict(base_url="https://chat.example.org", model="chat", api_key="sample")
    monkeypatch.setitem(_multimodal._CONFIG, "llm", llm)
    assert vision.configured_vision().api_key == ""
    sections, applied, rejected, restart = _apply_config_update({"multimodal": {"desktop_vision_use_chat": True}})
    assert not rejected and not restart and applied == ["multimodal.desktop_vision_use_chat"]
    mm.update(sections["multimodal"])
    endpoint = vision.configured_vision()
    assert endpoint.url == llm["base_url"] and endpoint.api_key == "sample" and endpoint.model == "chat"
    assert "sample" not in repr(endpoint)
    mm["enabled"] = False
    with pytest.raises(Stop):
        vision.configured_vision()


def test_visual_evidence_agrees_conflicts_or_is_missing():
    from app.infra.desktop_plan import region_of
    assert region_of((350, 12), 400, 240) == "右上"
    text = '{"类型":"按钮","区域":"右上","状态":"禁用"}'
    assert "仅供参考" in vision.structure(text)["交叉核对"]
    local = {"来源": "控件", "类型": "按钮", "区域": "右上"}
    assert "一致" in vision.structure(text, local)["交叉核对"]
    assert "冲突" in vision.structure(text, {**local, "区域": "左上"})["交叉核对"]
    assert "冲突" in vision.structure(text, {**local, "类型": "输入框"})["交叉核对"]
    for invalid in ("点击并发送", text.replace("禁用", "自动执行"), text[:-1] + ',"操作":"点击"}'):
        with pytest.raises(Stop):
            vision.structure(invalid)
