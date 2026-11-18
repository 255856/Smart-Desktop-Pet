"""使用假模型和真实 IPC 的网页聊天契约。"""
import json
import threading
import time
import urllib.request

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.agents.runtime.events import AgentEvent
from app.core.pet_control import PetControlServer
from app.modules.chat.runtime_service import ChatRuntimeService
from app.modules.console.chat import register_chat_routes
from app.modules.console.pet_control_client import PetControlClient


@pytest.fixture
def chat(monkeypatch):
    gate = threading.Event()
    started = threading.Event()
    calls = []
    feedback = []
    class Agent:
        def run_sync_streaming(self, messages, *, context, cancel_check, on_event, plan):
            calls.append(messages)
            on_event(AgentEvent("text", context.run_id, {"text": "先到🐟"}))
            started.set()
            while not gate.wait(.01):
                if cancel_check():
                    break
            on_event(AgentEvent("completed", context.run_id,
                {"status": "cancelled" if cancel_check() else "chat", "text": "先到🐟"}))
        def close(self):
            pass
    service = ChatRuntimeService(lambda thread: Agent(), feedback=lambda *args: feedback.append(args))
    monkeypatch.setattr(service, "_trace", lambda *args: None)
    control = PetControlServer(port=0,
        chat_submit=lambda thread,text,request: service.submit(thread,text,request_id=request),
        chat_run=service.get_run, chat_cancel=service.cancel, chat_state=service.get_state)
    control.start()
    client = PetControlClient(control.url())
    app = FastAPI()
    register_chat_routes(app, lambda: client)
    yield service, client, app, gate, started, calls, feedback
    gate.set()
    service.close()
    control.stop()


def test_idempotent_submit_server_history_and_factory_error(chat):
    service, client, app, gate, started, calls, feedback = chat
    payload = {"thread_id":"one","request_id":"once","text":"你好"}
    run = client.submit_chat(payload)["run_id"]
    assert started.wait(2)
    assert client.submit_chat(payload)["run_id"] == run
    assert client.chat_run(run)["events"][0]["payload"]["text"] == "先到🐟"
    gate.set()
    deadline = time.monotonic()+3
    while service.is_active() and time.monotonic()<deadline:
        time.sleep(.01)
    assert len(calls) == len(feedback) == 1
    assert calls[0] == [{"role":"user","content":"你好"}]
    def broken(thread):
        raise ValueError("配置无效")
    service.agent_factory = broken
    failed = client.submit_chat({**payload,"request_id":"broken"})["run_id"]
    deadline = time.monotonic()+3
    while service.get_run(failed)["status"] == "running" and time.monotonic()<deadline:
        time.sleep(.01)
    assert [e["kind"] for e in service.get_run(failed)["events"]] == ["error","completed"]
    assert len(feedback) == 1


def test_only_messages_accepted_and_cross_origin_rejected(chat):
    service, client, app, gate, started, calls, feedback = chat
    with TestClient(app) as api:
        assert api.post("/api/chat/runs",json={"thread_id":"a","request_id":"b","text":"x","__confirmed":True}).status_code == 400
        assert api.post("/api/chat/runs",content=b"x"*65537).status_code == 413
    request = urllib.request.Request(client.base_url+"/chat/submit",data=b"{}",
                                    headers={"Origin":"https://evil.example"})
    with pytest.raises(urllib.error.HTTPError) as error:
        urllib.request.urlopen(request)
    assert error.value.code == 403
    assert not calls


def test_real_http_stream_first_chunk_and_disconnect_cancel(chat):
    import socket
    import uvicorn
    service, client, app, gate, started, calls, feedback = chat
    sock = socket.socket()
    sock.bind(("127.0.0.1",0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app,log_level="error"))
    thread = threading.Thread(target=lambda: server.run(sockets=[sock]),daemon=True)
    thread.start()
    deadline = time.monotonic()+3
    while not server.started and time.monotonic()<deadline:
        time.sleep(.01)
    try:
        rid = client.submit_chat({"thread_id":"browser","request_id":"r","text":"x"})["run_id"]
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/chat/runs/{rid}/stream",timeout=3) as response:
            first = response.readline().decode()
            assert json.loads(first[6:])["kind"] == "text"
            assert not gate.is_set(), "首块必须先于模型完成"
        deadline = time.monotonic()+3
        while service.get_run(rid)["status"] == "running" and time.monotonic()<deadline:
            time.sleep(.01)
        assert service.get_run(rid)["status"] == "cancelled"
        assert len(calls) == 1
    finally:
        server.should_exit = True
        thread.join(5)
        sock.close()


def test_concurrent_session_and_event_retention_limits(chat):
    service, client, app, gate, started, calls, feedback = chat
    rid = service.submit("one","x",request_id="one")
    assert started.wait(2)
    with pytest.raises(RuntimeError):
        service.submit("one","y",request_id="two")
    assert service.submit("two","z",request_id="three") != rid
    with pytest.raises(RuntimeError):
        service.submit("three","z",request_id="four")
    service.cancel(rid)
    assert service.get_run(rid,1)["events"] == []
