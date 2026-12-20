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

    def history(self, device=None):
        return [{"role": "user", "content": "电脑留言"}]

    def publish(self, text, answer, can_share, *, source, finished):
        assert can_share()
        self.saved.append((text, answer))
        finished()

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
    service.close()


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


def test_console_tracks_mobile_and_restores_previous_jobs_once(mobile, tmp_path):
    from app.agents.runtime.trace import TraceRecorder

    service, api, bridge = mobile
    device = pair(service, api)
    recorder = TraceRecorder(tmp_path / "traces.db")
    try:
        run = api.post("/api/runs", json=MSG).json()["run_id"]
        assert bridge.started.wait(2)
        rows = recorder.list_run_summaries()
        assert len(rows) == 1 and rows[0]["goal"] == "你好" and rows[0]["mode"] == "mobile"
        assert rows[0]["status"] == "running"
        bridge.release.set()
        wait_for(lambda: not service.runtime.is_active())
        assert api.post("/api/runs", json=MSG).json()["run_id"] == run
        detail = recorder.get_run(rows[0]["id"])
        assert (detail["final_answer"], detail["status"]) == ("早安", "chat")
        assert device not in str(detail) and "不转发" not in str(detail)
        with service.db:
            service.db.execute(
                "INSERT INTO jobs(device,request,run,created,status,question,answer) VALUES(?,?,?,?,?,?,?)",
                (device, "previous", "a"*32, 12345, "blocked_by_policy", "旧问题", "旧回复"),
            )
        service.stop()
        for _ in range(2):
            again = MobileService(tmp_path, service.runtime, bridge, ORIGIN)
            again.close()
        new, old = recorder.list_runs()
        assert new["id"] == detail["id"]
        assert (old["goal"], old["final_answer"], old["started_at"]) == ("旧问题", "旧回复", 12345)
        assert old["status"] == "blocked_by_policy" and old["finished_at"] is None
        assert len(bridge.calls) == 1
    finally:
        recorder.close()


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


def test_portrait_stream_checks_permission_after_each_capture(mobile):
    service, api, bridge = mobile
    path = "/api/portrait/stream"
    assert api.get(path).status_code == 401
    device = pair(service, api)
    assert api.get(path).status_code == 403
    service.admin("permissions", device, ["mirror"])
    frames = iter([b"first", b"first", b"hidden"])

    def portrait():
        frame = next(frames)
        if frame == b"hidden":
            service.admin("permissions", device, [])
        return frame

    bridge.portrait = portrait
    response = api.get(path)
    assert response.headers["cache-control"] == "no-store"
    assert response.content == (5).to_bytes(4, "big") + b"first"
    assert api.get(path).status_code == 403


def test_mobile_transparent_frames_cached_and_png_fallback(monkeypatch):
    from app.modules.mobile.desktop import DesktopBridge
    from app.core.qt.qt_compat import QImage

    grabs = []
    image = QImage(520, 260, QImage.Format_ARGB32)
    image.fill(0x8000FF00)
    view = SimpleNamespace(isVisible=lambda: True,
                           grab=lambda: grabs.append(1) or SimpleNamespace(toImage=lambda: image))
    bridge = DesktopBridge(SimpleNamespace(_main_call=lambda fn: fn(),
                           pet=SimpleNamespace(renderer=SimpleNamespace(_webengine_view=view))))
    data = bridge.portrait()
    assert data.startswith((b"RIFF", b"\x89PNG"))
    assert bridge.portrait() is data and len(grabs) == 1
    restored = QImage.fromData(data)
    assert (restored.width(), restored.height(), restored.pixelColor(0, 0).alpha()) == (260, 130, 128)
    save = QImage.save
    monkeypatch.setattr(QImage, "save", lambda image, buf, fmt, q: fmt == "PNG" and save(image, buf, fmt, q))
    bridge.last_frame = 0
    assert bridge.portrait().startswith(b"\x89PNG")
    bridge.last_frame = 0
    view.isVisible = lambda: False
    assert bridge.portrait() is None


def test_mobile_short_music_request_needs_recent_same_device_context(mobile):
    from app.modules.mobile.commands import music_request

    service, api, _ = mobile
    first = pair(service, api)
    second = pair(service, api)
    now = int(time.time())
    with service.db:
        service.db.execute(
            "INSERT INTO jobs(device,request,created,status,question) VALUES(?,?,?,?,?)",
            (first, "old", now, "success", "关闭网易云音乐"),
        )
    pause = "那暂停音乐的播放"
    assert music_request(pause, service.recent_questions(first))[1]["action"] == "pause_music"
    assert music_request(pause, service.recent_questions(second)) is None
    assert music_request(pause, ["打开计算器", "关闭网易云音乐"]) is None
    with service.db:
        service.db.execute("UPDATE jobs SET created=?", (now-310,))
    assert music_request(pause, service.recent_questions(first)) is None
    for text in ("不要关闭网易云音乐", "关闭网易云音乐吗？", "怎么暂停网易云音乐", "解释“暂停网易云”",
                 "那搜梦回环但别播放", "搜梦回环然后发给小明并播放", "那搜梦回环这首歌播放一下吗"):
        assert music_request(text, ["关闭网易云音乐"]) is None


def test_retry_lost_pair_response_and_resume_approval(mobile):
    service, api, _ = mobile
    data = {"key": service.admin("pair")["key"], "name": "浏览器"}
    headers = {"X-Pet-Pair-Attempt": "b" * 32}
    assert api.post("/api/pair", json=data, headers={"X-Pet-Pair-Attempt": "bad"}).status_code == 400
    code = api.post("/api/pair", json=data, headers=headers).json()["code"]
    first_token = api.cookies.get(COOKIE)
    until = service.pending["until"]
    device = service.pending["id"]
    api.cookies.clear()
    assert api.get("/api/me").status_code == 401
    assert "code" not in api.get("/api/me").json()
    assert api.post("/api/pair", json=data, headers={"X-Pet-Pair-Attempt": "c" * 32}).status_code == 403
    assert api.post("/api/pair", json={**data, "name": "其他"}, headers=headers).status_code == 403
    assert api.post("/api/pair", json=data, headers=headers).json()["code"] == code
    # 两次响应即使乱序抵达，先前的 Cookie 也仍对应同一项待批准申请。
    assert api.cookies.get(COOKIE) == first_token
    assert service.pending["until"] == until
    assert api.get("/api/me").json()["code"] == code
    assert "code" not in api.get("/api/history").json()
    with pytest.raises(ValueError):
        service.admin("approve", device, ["mail"])
    service.admin("approve", device, ["sync"])
    assert api.get("/api/me").json()["options"] == ["sync"]
    assert api.post("/api/pair", json=data, headers=headers).status_code == 403


@pytest.mark.parametrize("action", ["expire", "reject", "pair"])
def test_pair_retry_cannot_revive_stale_request(mobile, action):
    service, api, _ = mobile
    data = {"key": service.admin("pair")["key"], "name": "手机"}
    headers = {"X-Pet-Pair-Attempt": "a" * 32}
    assert api.post("/api/pair", json=data, headers=headers).is_success
    if action == "expire":
        service.pending["until"] = 0
    else:
        service.admin(action, service.pending["id"])
    assert api.get("/api/me").status_code == 401
    assert api.post("/api/pair", json=data, headers=headers).status_code == 403


def test_desktop_changes_without_mobile_job_and_revoke_during_read(mobile):
    service, api, bridge = mobile
    device = pair(service, api)
    service.admin("permissions", device, ["sync"])
    snapshot = api.get("/api/history").json()
    path = "/api/history?since=" + snapshot["revision"]
    assert api.get(path).json() == {"revision": snapshot["revision"]}
    bridge.history = lambda device=None: [{"role": "user", "content": "新消息"}]
    changed = api.get(path).json()
    assert changed["messages"][0]["content"] == "新消息"
    assert changed["revision"] != snapshot["revision"]

    def revoke_during_read(device=None):
        service.admin("permissions", device, [])
        return [{"role": "user", "content": "不应返回"}]

    bridge.history = revoke_during_read
    result = api.get(path)
    assert result.status_code == 403 and "不应返回" not in result.text
    assert api.get(path).status_code == 403


def test_shared_chat_follows_visible_turns_and_hides_private_metadata():
    from app.modules.mobile.desktop import DesktopBridge
    from app.ui.chat_window.message import Message

    current = Message("assistant", "正在回复", thoughts=["隐藏"], tools=[("敏感",)])
    chat = SimpleNamespace(
        _generating=True, _current_bot_msg=current, _view_ctx_start=1, _ctx_start=1,
        history=[Message("user", "摘要")],
        _view_history=[Message("user", "上个人设"), Message("user", "本轮")],
    )
    bridge = DesktopBridge(SimpleNamespace(_main_call=lambda f: f(), _ensure_chat=lambda: chat))
    assert bridge.history() == [{"role": "user", "content": "本轮"}]
    assert bridge.history("a") == [
        {"role": "user", "content": "本轮"}, {"role": "assistant", "content": "正在回复"}
    ]
    chat._view_history.append(current)
    assert len(bridge.history("a")) == 2
    chat._generating = False
    chat._view_history = [Message("user", str(i)) for i in range(25)]
    assert len(bridge.history("a")) == 20 and bridge.history("a")[0]["content"] == "5"
    chat._view_history.clear()
    assert bridge.history("a") == []


def test_mobile_question_and_answer_in_real_chat_window(qapp, tmp_path, monkeypatch):
    from app.core.configuration.config import CharacterConfig, LLMConfig
    from app.modules.chat.chat_store import ChatStore
    from app.modules.mobile.desktop import DesktopBridge
    from app.ui import chat_window

    db = tmp_path / "desktop.db"
    monkeypatch.setattr(chat_window, "ChatStore", lambda **kw: ChatStore(db, legacy_json=None, **kw))
    chat = chat_window.ChatWindow(LLMConfig(), CharacterConfig(name="测试"), asr_enabled=False)
    bridge = DesktopBridge(SimpleNamespace(_main_call=lambda f: f(), _ensure_chat=lambda: chat))
    try:
        chat._generating = True
        done = []
        bridge.publish("同一个问题", "手机答复 [happiness]", lambda: True,
                       source=("phone", "first"), finished=lambda: done.append(True))
        assert not bridge.history() and not done
        chat._generating = False
        wait_for(lambda: qapp.processEvents() or done)
        assert "手机答复" in chat.chat_view.toPlainText()
        assert [m.content for m in ChatStore(db).all()] == ["同一个问题", "手机答复"]
        assert all(m["run"] == "first" for m in bridge.history("phone"))
        assert all("run" not in m for m in bridge.history("another"))
        assert [m["content"] for m in bridge.history()] == ["同一个问题", "手机答复"]
        chat._record_chat_message(chat_window.Message("user", "同一个问题"))
        assert len(bridge.history("phone")) == 3
        assert "run" not in bridge.history("phone")[-1]
        chat._on_clear()
        assert not bridge.history("phone")
    finally:
        chat.close()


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
    with TestClient(mobile_app(restarted), base_url=ORIGIN, cookies=api.cookies) as same_phone:
        assert same_phone.get("/api/me").json()["options"] == ["sync"]
        assert same_phone.get("/api/history").json()["messages"] == bridge.history()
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


def test_mobile_start_requires_origin_or_explicit_local_mode(tmp_path, monkeypatch):
    from app.modules.mobile import gateway

    monkeypatch.setattr(gateway, "PORT", 0)
    gate = gateway.Gateway(tmp_path, None, SimpleNamespace(reset_animation=lambda: None))
    try:
        for params in ({}, {"origin": ""}, {"mode": "local", "origin": ORIGIN}):
            with pytest.raises(ValueError, match="私网地址"):
                gate.manage({"op": "start", **params})
        assert not gate.thread
    finally:
        if gate.thread:
            gate.stop()
            gate.thread.join(4)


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
    bridge.publish("问题", "答复", lambda: service.has_option(device, "sync"),
                   source=(device, "run"), finished=lambda: None)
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


def test_mobile_desktop_schema_and_explanations(desktop):
    from app.agents.tools import _desktop
    from app.agents.prompting.prompt_layer import build_tool_handbook
    from app.modules.mobile.service import OPTIONS

    service, _, device, _ = desktop
    _desktop.register(service.bridge.ui.brain.tool_registry)
    service.admin("permissions", device, sorted(OPTIONS))
    agent = service.bridge.agent(service, device, "mobile:"+device)
    try:
        def actions(reg):
            schema = reg.get("desktop_control").parameters
            return schema["properties"]["steps"]["items"]["properties"]["action"]["enum"]

        assert "vision" not in actions(agent.registry) and "draft" not in actions(agent.registry)
        assert "vision" in actions(service.bridge.ui.brain.tool_registry)
        assert "focus" in actions(agent.registry)
        assert "手机桌面操作" in build_tool_handbook(registry=agent.registry, level=10)
        args = {"steps": [{"action": "focus", "window": "网易云音乐"}]}
        assert service.permits(device, "desktop_control", args)
        args["steps"][0]["action"] = "vision"
        assert "视觉" in service.denial(device, "desktop_control", args)
        args["steps"][0] = {"action": "click", "window": "当前窗口", "target": "播放"}
        assert "窗口" in service.denial(device, "desktop_control", args)
        service.admin("permissions", device, [])
        assert "桌面操作" in service.denial(device, "desktop_control", args)
    finally:
        agent.close()


def test_mobile_music_requests_follow_confirmation_and_scope(desktop, monkeypatch, tmp_path):
    from app.agents.tools import _desktop
    from app.infra import windows_desktop
    from app.infra.desktop_plan import Window
    from app.modules.mobile.service import OPTIONS
    from app.agents.runtime.trace import TraceRecorder
    from app.agents.runtime.langchain_agent import LangChainAgent

    service, api, device, calls = desktop
    _desktop.register(service.bridge.ui.brain.tool_registry)
    service.admin("permissions", device, sorted(OPTIONS))
    monkeypatch.setattr(service.bridge, "history", lambda: [])
    monkeypatch.setattr(service.bridge, "publish", Bridge().publish)
    monkeypatch.setattr(service.bridge, "animate", lambda *a: None)
    win = Window(1, 2, "网易云音乐", "cloudmusic.exe", 42)
    monkeypatch.setattr(windows_desktop, "prepare", lambda steps: {"网易云音乐": win})

    def execute(steps, scope, cancel, *, music=None):
        assert scope == {"网易云音乐": win} and not cancel()
        calls.append((steps[0], music))
        return ["已执行测试动作"]

    async def no_llm(*a, **kw):
        yield ("done", "未识别为单独的操作", {})

    monkeypatch.setattr(windows_desktop, "execute", execute)
    monkeypatch.setattr(LangChainAgent, "_run", no_llm)
    for i, (text, action) in enumerate([
        ("关闭网易云音乐", "close_music"), ("那暂停音乐的播放", "pause_music"),
        ("那搜梦回环这首歌播放一下吧", "search"), ("关闭网易云音乐这个应用", "close_music"),
    ]):
        job = api.post("/api/runs", json={"request_id": str(i)*20, "text": text}).json()["run_id"]
        wait_for(lambda: service.listing(device)["reviews"] or not service.runtime.is_active())
        reviews = service.listing(device)["reviews"]
        assert len(reviews) == 1 and len(calls) == i, service.job(device, job)["answer"]
        review, = reviews
        assert "网易云音乐" in review["args"] and action in review["args"]
        if action == "search":
            assert "播放" in review["args"] and "梦回环" in review["args"]
        service.decide(device, job, review["id"], i != 3)
        wait_for(lambda: not service.runtime.is_active())
        if i != 3:
            assert calls[-1][0]["action"] == action
    assert len(calls) == 3 and calls[2][1].play and not calls[2][1].launch
    assert calls[2][0]["text"] == "梦回环"
    assert service.job(device, job)["status"] == "rejected_by_user"
    recorder = TraceRecorder(tmp_path / "traces.db")
    try:
        rows = recorder.list_runs(include_events=True)
        assert len(rows) == 4 and all(r["tool_calls"] == 1 for r in rows)
        assert all(r["mode"] == "mobile" and r["status"] != "running" for r in rows)
        assert all("args" not in e["payload"] for r in rows for e in r["events"])
    finally:
        recorder.close()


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
