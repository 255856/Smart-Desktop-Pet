import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.modules.notifications.repository import NotificationStore
from app.modules.console import dashboard


def test_notification_states_persist_independently_and_archive_is_reversible(tmp_path):
    path = tmp_path / "inbox.db"
    store = NotificationStore(path)
    nid = store.publish("休息一下", "站起来走走", category="reminder")["id"]
    store.update(nid, "read")
    assert NotificationStore(path).list(status="unread")["total"] == 0
    assert store.list(status="pending")["total"] == 1
    store.update(nid, "handle")
    store.update(nid, "unread")
    item = store.get(nid)
    assert item["handled_at"] and item["read_at"] is None
    store.update(nid, "archive")
    assert store.list()["total"] == 0
    assert store.list(archived=True)["total"] == 1
    store.update(nid, "restore")
    store.update(nid, "reopen")
    assert store.list()["counts"] == {"unread": 1, "pending": 1, "archived": 0}


def test_repeated_job_updates_do_not_duplicate_or_reset_read_state(tmp_path):
    store = NotificationStore(tmp_path / "inbox.db")
    kwargs = {"key": "voice:job", "category": "task", "target": "voice"}
    store.publish("合成失败", "服务离线", **kwargs)
    store.update("voice:job", "read")
    store.update("voice:job", "handle")
    store.publish("合成失败", "服务离线", **kwargs)
    assert store.get("voice:job")["read_at"]
    store.publish("合成完成", "可以播放了", **kwargs)
    assert store.list()["total"] == 1
    assert store.get("voice:job")["read_at"] is None
    assert store.get("voice:job")["handled_at"]


def test_concurrent_publish_and_pagination(tmp_path):
    store = NotificationStore(tmp_path / "inbox.db")
    store.publish("初始化", "", key="same")
    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(lambda i: NotificationStore(store.path).publish("同一任务", str(i), key="same"), range(20)))
    assert store.list()["total"] == 1
    for i in range(35):
        store.publish(f"消息 {i}", "", key=f"item:{i}")
    first = store.list(limit=20)
    second = store.list(limit=20, offset=20)
    assert first["total"] == 36
    assert len(first["items"]) == 20 and len(second["items"]) == 16
    assert {n["id"] for n in first["items"]}.isdisjoint(n["id"] for n in second["items"])
    with pytest.raises(ValueError):
        store.update("same", "read_at = 0")


@pytest.fixture
def inbox_client(tmp_path, monkeypatch):
    monkeypatch.setattr(dashboard, "_project_root", lambda: tmp_path)
    calls = []

    class Control:
        def action(self, action, **params):
            calls.append((action, params))
            if action == "companion_snapshot":
                return {"ok": True, "name": "测试桌宠", "pet": {"level": 4}, "reminders": []}
            return {"ok": True}

    monkeypatch.setattr(dashboard, "_pet_control", lambda *a, **kw: Control())
    with TestClient(dashboard.create_app(tmp_path / "traces.db")) as client:
        yield client, NotificationStore(tmp_path / "notifications.db"), calls


def test_inbox_api_actions_and_local_origin(inbox_client):
    client, store, calls = inbox_client
    nid = store.publish("提醒", "喝水", category="reminder")["id"]
    assert client.get("/api/today").json()["character"] == "测试桌宠"
    assert client.get("/api/inbox?category=email").json()["items"] == []
    assert client.get("/api/inbox?status=invalid").status_code == 400
    assert client.post("/api/inbox/absent", json={"action": "read"}).status_code == 404
    assert client.post(f"/api/inbox/{nid}", json={"action": "snooze"}).json()["ok"]
    assert calls[-1][0] == "reminder_snooze" and calls[-1][1]["text"] == "喝水"
    assert store.get(nid)["handled_at"] and store.get(nid)["read_at"] is None
    response = client.post(f"/api/inbox/{nid}", json={"action": "read"}, headers={"Origin": "https://example.com"})
    assert response.status_code == 403 and store.get(nid)["read_at"] is None
    assert client.get("/static/theme.css").headers["content-type"].startswith("text/css")
    assert client.get("/static/companion.js").headers["content-type"].startswith("text/javascript")


def test_dashboard_lists_only_fetch_summaries_when_requested(inbox_client):
    client, store, _ = inbox_client
    store.publish("提醒", "通知正文", category="reminder")
    recorder = client.app.state.trace_recorder
    rid = recorder.begin_run("查日期", meta={"detail": "执行参数"})
    recorder.end_run(rid, final_answer="回复全文")
    active = recorder.begin_run("新消息")
    try:
        today = client.get("/api/today?compact=true").json()
        assert today["inbox"]["counts"]["unread"] == 1
        assert "items" not in today["inbox"]
        runs = client.get("/api/runs?limit=2&compact=true").json()
        assert today["runs"] == runs
        assert [r["id"] for r in runs] == [active, rid]
        assert runs[0]["alive"] and runs[0]["status"] == "running"
        assert runs[1]["goal"] == "查日期" and runs[1]["status"] == "success"
        assert not {"meta", "final_answer", "events"} & runs[1].keys()
        assert client.get("/api/runs?limit=1&compact=true").json() == runs[:1]
        assert client.get("/api/runs/" + rid).json()["final_answer"] == "回复全文"
        # 旧版控制台和其它本地调用仍能取得原有字段。
        assert client.get("/api/runs").json()[1]["meta"] == {"detail": "执行参数"}
        assert client.get("/api/today").json()["inbox"]["items"][0]["body"] == "通知正文"
    finally:
        recorder.end_run(active)


def test_avatar_resolves_from_project_root_without_leaving_avatar_directory(inbox_client):
    client, store, _ = inbox_client
    avatars = store.path.parent / "assets" / "avatars"
    avatars.mkdir(parents=True)
    (avatars / "test.jpg").write_bytes(b"test-image")
    assert client.get("/api/avatar", params={"path": "assets/avatars/test.jpg"}).content == b"test-image"
    assert client.get("/api/avatar", params={"path": "../outside.jpg"}).status_code == 400


def test_inbox_reads_do_not_wait_for_voice_task_scans(inbox_client, monkeypatch):
    client, store, _ = inbox_client
    for i in range(67):
        store.publish(str(i), "通知正文", key=str(i))
    def scan():
        raise AssertionError("收件箱请求不应扫描语音文件")
    client.app.state.voice_jobs.stop()
    monkeypatch.setattr(client.app.state.voice_jobs, "list", scan)
    assert client.get("/api/inbox?limit=30").json()["total"] == 67
    assert client.get("/api/inbox/counts").json()["counts"]["unread"] == 67


def test_voice_jobs_sync_notifications_and_confine_audio(inbox_client):
    client, store, calls = inbox_client
    output = store.path.parent / "voice_out"
    output.mkdir()
    audio = output / "done.wav"
    audio.write_bytes(b"RIFFtest")
    def write(job_id, **fields):
        (output / f"{job_id}.voicejob.json").write_text(json.dumps({"id": job_id, **fields}), "utf-8")
    write("done", state="done", text="朗读", path=str(audio), created=1)
    write("pending", state="pending", text="排队", created=2)
    write("retry", state="failed", text="唱歌", created=3, retry_args={"song": "test"}, tool="mcp_voice_sing")
    assert len(client.get("/api/voice/jobs").json()["items"]) == 3
    assert client.get("/api/inbox?category=task").json()["total"] == 2
    store.update("voice:done", "read")
    client.get("/api/voice/jobs")
    assert store.get("voice:done")["read_at"]
    assert client.get("/api/voice/jobs/done/audio").content == b"RIFFtest"
    assert client.post("/api/voice/jobs/pending", json={"action": "cancel"}).json()["ok"]
    assert (output / "pending.voicejob.json.cancel").exists()
    assert client.post("/api/voice/jobs/done", json={"action": "retry"}).status_code == 409
    assert client.post("/api/voice/jobs/retry", json={"action": "retry"}).json()["ok"]
    assert calls[-1][0] == "voice_job_retry"
    outside = output.parent / "secret.wav"
    outside.write_bytes(b"private")
    write("escape", state="done", path=str(outside))
    assert client.get("/api/voice/jobs/escape/audio").status_code == 404
    assert client.post("/api/voice/jobs/bad%20id", json={"action": "cancel"}).status_code == 400


def test_voice_output_uses_configured_directory_without_creating_it(tmp_path):
    from app.modules.console.voice_jobs import VoiceJobs
    config = tmp_path / "app" / "core" / "companion_config.yaml"
    config.parent.mkdir(parents=True)
    config.write_text("voice:\n  output_dir: data/custom_audio\n", "utf-8")
    jobs = VoiceJobs(tmp_path / "isolated", tmp_path, NotificationStore(tmp_path / "inbox.db"))
    assert jobs.output_dir() == (tmp_path / "isolated" / "custom_audio").resolve()
    assert jobs.list() == []
    assert not jobs.output_dir().exists()
