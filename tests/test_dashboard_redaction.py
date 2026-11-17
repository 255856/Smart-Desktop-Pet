import asyncio

import pytest

pytest.importorskip("fastapi")
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient

from app.agents.runtime.trace import TraceRecorder
from app.modules.console import dashboard


@pytest.fixture
def redaction_app(tmp_path, monkeypatch):
    secret = "synthetic-review-key-1234"
    config = tmp_path / "config.yaml"
    config.write_text("llm:\n  api_key: " + secret + "\n", encoding="utf-8")
    recorder = TraceRecorder(tmp_path / "traces.db")
    run_id = recorder.begin_run("test")
    recorder.record(run_id, "tool", {"result": secret})
    recorder.end_run(run_id, final_answer=secret)
    recorder.close()
    monkeypatch.setattr(dashboard, "_project_root", lambda: tmp_path)
    app = dashboard.create_app(tmp_path / "traces.db")
    yield app, config, secret, run_id


def test_trace_json_redacts_configured_secret(redaction_app):
    app, config, secret, run_id = redaction_app
    with TestClient(app) as client:
        response = client.get("/api/runs/" + run_id)

    assert response.status_code == 200
    assert secret not in response.text
    assert response.json()["final_answer"] == "***REDACTED***"
    assert response.json()["events"][0]["payload"]["result"] == "***REDACTED***"


def test_secret_split_across_stream_chunks_is_redacted(redaction_app):
    app, config, secret, run_id = redaction_app

    @app.get("/test-stream")
    async def stream():
        async def chunks():
            for chunk in ("before:", secret[:8], secret[8:15], secret[15:], ":after"):
                yield chunk
        return StreamingResponse(chunks(), media_type="text/event-stream")

    with TestClient(app) as client:
        response = client.get("/test-stream")

    assert response.text == "before:***REDACTED***:after"
    assert "content-length" not in response.headers


def test_changed_key_is_redacted_without_restart(redaction_app):
    app, config, secret, run_id = redaction_app
    new_secret = "updated-review-key-5678"

    @app.get("/test-changed-key")
    async def changed_key():
        return {"old": secret, "new": new_secret}

    with TestClient(app) as client:
        config.write_text("llm:\n  api_key: " + new_secret + "\n", encoding="utf-8")
        response = client.get("/test-changed-key")

    assert secret not in response.text
    assert new_secret not in response.text
    assert response.json() == {"old": "***REDACTED***", "new": "***REDACTED***"}


def test_unrelated_stream_event_is_sent_without_waiting_for_next_chunk():
    async def check():
        first_sent = False

        async def chunks():
            yield b"data: ping\n\n"
            assert first_sent
            yield b"data: done\n\n"

        redacted = dashboard._redacted_chunks(chunks(), {"long-synthetic-secret-1234"})
        assert await redacted.__anext__() == b"data: ping\n\n"
        first_sent = True
        assert await redacted.__anext__() == b"data: done\n\n"
        await redacted.aclose()

    asyncio.run(check())


@pytest.mark.parametrize("text,secrets,expected", [
    ("abcdef", {"abcdef", "abc"}, "***REDACTED***"),
    ("abcdef", {"abcdef", "cde"}, "***REDACTED***"),
    ("abcx", {"abcdef", "abc"}, "***REDACTED***x"),
    ("before密钥测试after", {"密钥测试"}, "before***REDACTED***after"),
    ("secretsecret", {"secret"}, "***REDACTED******REDACTED***"),
])
def test_stream_redaction_handles_overlaps_and_utf8_boundaries(text, secrets, expected):
    async def check():
        async def chunks():
            for value in text.encode("utf-8"):
                yield bytes([value])

        output = b"".join([chunk async for chunk in dashboard._redacted_chunks(chunks(), secrets)])
        assert output.decode("utf-8") == expected

    asyncio.run(check())
