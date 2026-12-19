"""用独立数据目录测试配对、跨端权限、断线续读和确认。"""

import json
import asyncio
from types import SimpleNamespace
import threading
import time

import pytest
from fastapi.testclient import TestClient

from app.agents.runtime.events import AgentEvent, current_run_context
from app.modules.chat.runtime_service import ChatRuntimeService
from app.modules.mobile.gateway import COOKIE, checked_origin, mobile_app
from app.modules.mobile.service import MobileService

ORIGIN = "https://pet.example.ts.net"
HEADERS = {"Origin": ORIGIN, "X-Pet-Mobile": "1"}
MSG = {"text": "你好", "request_id": "x" * 20}


class Bridge:
    def __init__(self):
        self.started = threading.Event()
        self.release = threading.Event()
        self.calls = []
        self.approvals = []
        self.saved = []

    def agent(self, service, device, thread):
        self.service, self.device = service, device
        return self

    def state(self):
        return {"name": "小汐", "level": 4, "mood": 75}

    def history(self):
        return [{"role": "user", "content": "电脑留言"}]

    def publish(self, text, answer, can_share):
        assert can_share()
        self.saved.append((text, answer))

    def run_sync_streaming(self, messages, *, context, cancel_check, on_event, plan):
        self.calls.append(messages)
        rid = context.run_id
        on_event(AgentEvent("reasoning", rid, {"text": "不转发"}))
        on_event(AgentEvent("text", rid, {"text": "早"}))
        self.started.set()
        if messages[-1]["content"] == "确认":
            token = current_run_context.set(context)
            try:
                self.approvals.append(
                    self.service.confirm(self.device, "send_email", {"body": "测试"}, timeout=3)
                )
            finally:
                current_run_context.reset(token)
        while not self.release.wait(0.01) and not cancel_check():
            pass
        on_event(
            AgentEvent(
                "completed", rid, {"status": "cancelled" if cancel_check() else "chat", "text": "早安"}
            )
        )

    def close(self):
        pass

    def portrait(self):
        return b"test"

    def transcribe(self, audio):
        return "测试草稿"


@pytest.fixture
def mobile(tmp_path, monkeypatch):
    runtime = ChatRuntimeService()
    monkeypatch.setattr(runtime, "_trace", lambda *_: None)
    bridge = Bridge()
    service = MobileService(tmp_path, runtime, bridge, ORIGIN)
    with TestClient(mobile_app(service), base_url=ORIGIN, headers=HEADERS) as client:
        yield service, client, bridge
    bridge.release.set()
    service.stop()
    runtime.close()
    service.db.close()


def pair(service, client):
    data = service.admin("pair")
    assert data["qr"].startswith("data:image/png")
    body = {"name": "手机", "key": data["key"]}
    result = client.post("/api/pair", json=body)
    assert result.status_code == 200
    cookie = result.headers["set-cookie"].lower()
    assert "secure" in cookie and "httponly" in cookie and "samesite=strict" in cookie
    assert client.post("/api/pair", json=body).status_code == 403
    assert client.get("/api/me").status_code == 425
    pending = service.admin()["pending"]
    assert pending["code"] == result.json()["code"]
    service.admin("approve", pending["id"])
    assert client.get("/api/me").json()["options"] == []
    return pending["id"]


def wait_for(fn):
    end = time.monotonic() + 4
    while not fn():
        assert time.monotonic() < end
        time.sleep(0.02)


def test_mobile_auth_and_isolation(mobile):
    service, api, _ = mobile
    for path in ("/", "/mobile.js", "/icon-192.png", "/manifest.webmanifest", "/sw.js"):
        assert api.get(path).status_code == 200
    assert api.get("/api/runs").status_code == 401
    assert api.get("/docs").status_code == 404
    assert api.get("/", headers={"host": "localhost"}).status_code == 403
    assert api.post("/api/pair", json={}, headers={"Origin": "https://other.example"}).status_code == 403
    key = service.admin("pair")["key"]
    service.pair_key = (service.pair_key[0], 0)
    assert api.post("/api/pair", json={"key": key, "name": "手机"}).status_code == 403
    device = pair(service, api)
    assert api.get("/api/settings/secret").status_code == 404
    assert api.get("/api/history").status_code == 403
    assert api.get("/api/portrait").status_code == 403
    assert api.post("/api/voice", content=b"0" * 4000).status_code == 403
    assert api.post("/api/runs", json={**MSG, "thread_id": "default"}).status_code == 400
    assert api.post("/api/runs", json=MSG, headers={"x-pet-mobile": ""}).status_code == 403
    assert not service.permits(device, "get_current_time", {})
    service.admin("permissions", device, ["voice", "mirror", "basic", "desktop", "notes"])
    assert service.permits(device, "get_current_time", {})
    assert not service.permits(device, "run_script", {})
    assert not service.permits(device, "desktop_control", {"steps": [{"action": "vision"}]})
    assert not service.permits(device, "create_file", {"path": str(service.notes.parent / "file.txt")})
    assert service.permits(device, "create_file", {"path": str(service.notes / "file.md")})
    assert api.get("/api/portrait").content == b"test"
    assert api.post("/api/voice", content=b"0" * 4000).json()["text"] == "测试草稿"
    assert api.post("/api/voice", content=b"0" * 960002).status_code == 413
    service.admin("revoke", device)
    assert api.get("/api/me").status_code == 401


def test_mobile_resume_dedup_and_history(mobile, tmp_path):
    service, api, bridge = mobile
    device = pair(service, api)
    service.admin("permissions", device, ["sync"])
    assert api.get("/api/history").json()["messages"] == bridge.history()
    first = api.post("/api/runs", json=MSG)
    assert first.status_code == 202 and bridge.started.wait(2)
    run = first.json()["run_id"]
    assert bridge.calls[0][0]["content"] == "电脑留言"
    assert api.post("/api/runs", json=MSG).json()["run_id"] == run
    assert api.post("/api/runs", json={**MSG, "text": "不同"}).status_code == 409
    service.runtime._runs[run].observed_at -= 65
    bridge.release.set()
    wait_for(lambda: not service.runtime.is_active())
    assert bridge.saved == [("你好", "早安")]
    stream = "/api/runs/" + run + "/stream"
    s = api.get(stream)
    assert "不转发" not in s.text and "id: 2" in s.text and "早安" in s.text
    s = api.get(stream, headers={"Last-Event-ID": "2"})
    assert "id: 2" not in s.text and "id: 3" in s.text
    assert api.get(stream + "?after_seq=40").status_code == 400
    with TestClient(mobile_app(service), base_url=ORIGIN, headers=HEADERS) as other:
        pair(service, other)
        assert not other.get("/api/runs").json()["jobs"]
        assert other.get(stream).status_code == 404
        assert other.post("/api/runs/" + run + "/cancel").status_code == 404
    service.stop()
    restarted = MobileService(tmp_path, ChatRuntimeService(), bridge, ORIGIN)
    assert restarted.submit(device, MSG["request_id"], MSG["text"]) == run
    assert restarted.page(device, run, 0)[0][1]["text"] == "早安"
    assert len(bridge.calls) == 1
    restarted.db.close()
    restarted.runtime.close()


@pytest.mark.parametrize("choice", ["approve", "reject", "revoke", "cancel", "expire"])
def test_mobile_confirmation(mobile, choice):
    service, api, bridge = mobile
    device = pair(service, api)
    service.admin("permissions", device, ["mail"])
    run = api.post("/api/runs", json={**MSG, "text": "确认"}).json()["run_id"]
    wait_for(lambda: service.listing(device)["reviews"])
    ticket = api.get("/api/runs").json()["reviews"][0]
    assert json.loads(ticket["args"]) == {"body": "测试"}
    path = "/api/runs/" + run + "/decision"
    body = {"ticket": ticket["id"], "choice": "approve"}
    assert api.post(path, json={**body, "args": "修改"}).status_code == 400
    assert api.post(path, json={**body, "ticket": "other"}).status_code == 409
    if choice == "expire":
        service.reviews[ticket["id"]]["expires"] = 0
        assert api.post(path, json=body).status_code == 409
    elif choice == "revoke":
        service.admin("revoke", device)
        assert api.get("/api/runs").status_code == 401
    elif choice == "cancel":
        assert api.post("/api/runs/" + run + "/cancel").status_code == 200
    else:
        assert api.post(path, json={**body, "choice": choice}).status_code == 200
        assert api.post(path, json=body).status_code == 409
    bridge.release.set()
    wait_for(lambda: not service.runtime.is_active())
    assert bridge.approvals == [choice == "approve"]


@pytest.mark.parametrize(
    "origin", ["http://0.0.0.0:8767", "https://unknown.com", "https://pet.name.ts.net/extra"]
)
def test_mobile_origin(origin):
    with pytest.raises(ValueError):
        checked_origin(origin)


def test_network_check_uses_sync_and_private_serve_only():
    from app.modules.mobile.network import describe_network

    host = "pet.example.ts.net"
    status = {"BackendState": "Running", "Self": {"Online": True, "DNSName": host + "."}}
    proxy = {"Web": {host + ":443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8767"}}}}}
    assert describe_network(status, {"Foreground": {"test": proxy}})["origin"] == ORIGIN
    assert "origin" not in describe_network({**status, "Health": ["fetch control key: reset"]}, proxy)
    assert "origin" not in describe_network(status, {**proxy, "AllowFunnel": {host + ":443": True}})
    proxy["Web"][host + ":443"]["Handlers"]["/"]["Proxy"] = "http://127.0.0.1:8766"
    assert "origin" not in describe_network(status, proxy)


def test_revoked_sync_drops_delayed_desktop_write(mobile, monkeypatch):
    from app.modules.mobile.desktop import DesktopBridge
    from app.core.qt.qt_compat import QTimer

    service, api, _ = mobile
    device = pair(service, api)
    service.admin("permissions", device, ["sync"])
    delayed, stored = [], []
    monkeypatch.setattr(QTimer, "singleShot", lambda _, callback: delayed.append(callback))
    chat = SimpleNamespace(
        _generating=True,
        _record_chat_message=stored.append,
        chat_store=SimpleNamespace(add=lambda *_: None),
        _render_message=lambda *_: None,
    )
    bridge = DesktopBridge(SimpleNamespace(_main_call=lambda fn: fn(), _ensure_chat=lambda: chat))
    bridge.publish("问题", "答复", lambda: service.has_option(device, "sync"))
    service.admin("permissions", device, [])
    chat._generating = False
    delayed.pop()()
    assert not stored


@pytest.fixture
def desktop(mobile, tmp_path, monkeypatch):
    from app.agents.runtime.brain_controller import BrainController
    from app.agents.tools import ToolRegistry, Tool
    from app.core.configuration.config import load_config
    from app.modules.mobile.desktop import DesktopBridge
    from app.modules.pet.state import PetState
    from app.modules.pet.feedback import StateSnapshot
    from app.agents.memory import _companion_log

    monkeypatch.setattr(_companion_log, "trace_decision", lambda **kwargs: None)
    service, api, _ = mobile
    device = pair(service, api)
    calls = []
    reg = ToolRegistry()
    reg.register(
        Tool(
            "open_app",
            "模拟打开应用",
            {"type": "object", "properties": {"app_name": {"type": "string"}}, "required": ["app_name"]},
            lambda app_name: calls.append(app_name) or "已打开",
        )
    )
    cfg = load_config()
    cfg.brain.tools_enabled = True
    state = PetState(level=10)
    brain = SimpleNamespace(
        cfg=cfg, tool_registry=reg, root=tmp_path, skills_dir=tmp_path / "skills", memory=None
    )
    brain.create_agent = lambda **kwargs: BrainController.create_agent(brain, **kwargs)
    ui = SimpleNamespace(
        brain=brain,
        state=state,
        _main_call=lambda f: f(),
        state_mgr=SimpleNamespace(latest_snapshot=lambda: StateSnapshot.from_state(state)),
    )
    service.bridge = DesktopBridge(ui)
    return service, api, device, calls


@pytest.mark.parametrize("enabled", [False, True])
def test_mobile_memory_only_when_enabled(desktop, monkeypatch, enabled):
    from app.agents.prompting import prompt_layer

    service, _, device, _ = desktop
    service.admin("permissions", device, ["memory"] if enabled else [])
    monkeypatch.setattr(prompt_layer, "_memory_block_provider", lambda query: "专属测试记忆")
    agent = service.bridge.agent(service, device, "mobile:" + device)
    assert not agent.cfg.enable_checkpointer and not agent.cfg.project_orchestration
    assert not agent.registry.get("open_app")
    assert not service.permits(device, "remember_fact", {"supersedes": "old"})
    captured = []

    async def fake_stream(data, *args, **kwargs):
        captured.extend(str(m.content) for m in data["messages"])
        yield ("done",)

    async def run():
        async for _ in agent._run([{"role": "user", "content": "测试召回"}]):
            pass

    monkeypatch.setattr(agent, "_agent", object())
    monkeypatch.setattr(agent, "_astream_with_retry", fake_stream)
    try:
        asyncio.run(run())
        assert "测试召回" in captured
        assert any("专属测试记忆" in item for item in captured) == enabled
    finally:
        agent.close()


@pytest.mark.parametrize("choice", ["approve", "reject", "revoke"])
def test_real_mobile_middleware_once(desktop, monkeypatch, choice):
    from app.agents.runtime.langchain_agent import LangChainAgent, _internal_tool_to_langchain
    from langgraph.prebuilt.tool_node import ToolCallRequest

    service, api, device, calls = desktop
    service.admin("permissions", device, ["desktop"])
    outcomes = []

    def run(agent, messages, *, context, on_event, **kwargs):
        gate = agent._confirm_ctrl.as_middleware()
        tool = _internal_tool_to_langchain(agent.registry.get("open_app"), agent.registry)

        async def invoke():
            req = ToolCallRequest(
                tool=tool,
                tool_call={
                    "type": "tool_call",
                    "id": "action1",
                    "name": "open_app",
                    "args": {"app_name": "计算器"},
                },
                state={},
                runtime=None,
            )

            async def handler(request):
                return await tool.ainvoke(request.tool_call)

            for _ in range(2):
                reply = await gate.awrap_tool_call(req, handler)
                outcomes.append((reply.artifact or json.loads(reply.content))["status"])

        token = current_run_context.set(context)
        try:
            asyncio.run(invoke())
        finally:
            current_run_context.reset(token)
        on_event(AgentEvent("completed", context.run_id, {"status": "chat", "text": "完成"}))

    monkeypatch.setattr(LangChainAgent, "run_sync_streaming", run)
    run_id = api.post("/api/runs", json=MSG).json()["run_id"]
    wait_for(lambda: service.listing(device)["reviews"])
    assert calls == []
    ticket = service.listing(device)["reviews"][0]
    assert json.loads(ticket["args"]) == {"app_name": "计算器"}
    if choice == "revoke":
        service.admin("permissions", device, [])
    else:
        assert api.post(
            "/api/runs/" + run_id + "/decision", json={"choice": choice, "ticket": ticket["id"]}
        ).is_success
    wait_for(lambda: not service.runtime.is_active())
    assert len(outcomes) == 2 and all((s == "ok") == (choice == "approve") for s in outcomes), outcomes
    assert calls == (["计算器"] if choice == "approve" else [])
    assert "mobile:" + device not in service.runtime._history
