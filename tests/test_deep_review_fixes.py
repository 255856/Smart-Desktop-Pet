"""审查中发现的失败、并发及输入边界回归；仅使用临时数据。"""
import json
import sqlite3
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import httpx
import pytest

from app.core.configuration.settings_store import SettingsStore


@pytest.mark.parametrize("contents", ["[]", "null", "42"])
def test_invalid_settings_preserved_and_backup_validated(tmp_path, contents):
    path = tmp_path / "settings.json"
    path.write_text(contents)
    path.with_suffix(".bak.json").write_text('{"scale": 0.7}')
    store = SettingsStore(path)
    assert store.get("scale") == 0.7
    assert store.recovery_warning
    assert path.read_text() == contents
    store.set("scale", 0.8)
    assert list(tmp_path.glob("*.corrupt-*"))[0].read_text() == contents


def test_settings_failure_rolls_back_memory_and_yaml(tmp_path, monkeypatch):
    from app.core.configuration.pet_settings import SettingsService
    from app.core.configuration import settings_store
    path = tmp_path / "settings.json"
    config = tmp_path / "config.yaml"
    config.write_text("llm:\n  model: old\n")
    store = SettingsStore(path)
    store.set("model_name", "old")
    original = settings_store.os.replace

    def fail_cache(source, dest):
        if str(dest) == str(path):
            raise OSError("cache write failed")
        return original(source, dest)

    monkeypatch.setattr(settings_store.os, "replace", fail_cache)
    svc = SettingsService(store, project_root=tmp_path)
    applied = []
    svc.apply_hook = applied.append
    result = svc.update({"model_name": "new", "scale": 0.8})
    assert not result["ok"] and not applied
    assert store.get("model_name") == "old"
    assert json.loads(path.read_text())["model_name"] == "old"
    assert "model: old" in config.read_text()


def test_wal_backup_contains_committed_rows_and_missing_is_failure(tmp_path):
    from app.modules.console.dashboard import _pack_files
    source = tmp_path / "source.db"
    with closing(sqlite3.connect(source)) as live:
        live.execute("PRAGMA journal_mode=WAL")
        live.execute("CREATE TABLE items(value)")
        live.execute("INSERT INTO items VALUES('committed')")
        live.commit()
        result = _pack_files([source], tmp_path / "backups", "test.zip")
        assert result["ok"]
        with zipfile.ZipFile(result["archive"]) as archive:
            archive.extract("source.db", tmp_path / "restore")
        with closing(sqlite3.connect(tmp_path / "restore/source.db")) as restored:
            assert restored.execute("SELECT value FROM items").fetchone()[0] == "committed"
    assert not _pack_files([tmp_path / "missing"], tmp_path / "backups", "missing.zip")["ok"]


@pytest.mark.parametrize("arguments", [42, ["x"], "[]", "null"])
def test_bad_tool_arguments_return_result(arguments):
    from app.agents.tools._core import Tool, ToolRegistry
    reg = ToolRegistry()
    reg.register(Tool("probe", "probe", {"type": "object", "required": ["x"],
                     "properties": {"x": {"type": "integer"}}}, lambda x: "ok"))
    assert reg.execute("probe", arguments).error_code == "bad_args"
    assert reg.execute("probe", {"x": "bad"}).error_code == "bad_args"


def test_explicit_empty_prefix_does_not_restore_defaults(monkeypatch):
    from types import SimpleNamespace
    from app.agents.tools import _core
    reg = _core.ToolRegistry()
    reg.seal_baseline()
    monkeypatch.setattr(_core, "load_tool_allowlist", lambda: SimpleNamespace(
        from_yaml=True, exact=frozenset(), prefixes=()))
    assert not reg._allowlist_allows("mcp_fs_unlisted")[0]


def test_concurrent_edit_and_multi_edit_keep_both_updates(tmp_path, monkeypatch):
    from app.agents.tools import _file
    path = tmp_path / "shared.txt"
    path.write_text("alpha beta")
    monkeypatch.setattr(_file, "_HOME", tmp_path)
    atomic = _file._atomic_write_text

    def slow_write(*args):
        time.sleep(0.1)
        atomic(*args)

    monkeypatch.setattr(_file, "_atomic_write_text", slow_write)
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(_file.edit_file, str(path), "alpha", "ALPHA")
        second = pool.submit(_file.multi_edit, str(path), [{"old_string": "beta", "new_string": "BETA"}])
        assert "已修改" in first.result()
        assert "已批量修改" in second.result()
    assert path.read_text() == "ALPHA BETA"


def test_private_audio_address_rejected_before_network(monkeypatch):
    from scripts.rvc.audio_source import probe_audio
    monkeypatch.setattr(httpx.Client, "send", lambda *a, **kw: pytest.fail("private request sent"))
    with pytest.raises(RuntimeError, match="私有"):
        probe_audio("http://127.0.0.1/private")


def test_fetch_stops_large_decompressed_stream(monkeypatch):
    from app.agents.tools import _webfetch
    from app.agents.tools._core import ToolRegistry
    from app.core.network import public_http
    monkeypatch.setattr(public_http.socket, "getaddrinfo", lambda *a, **k: [(2, 1, 6, "", ("8.8.8.8", 80))])
    seen = []

    class Body(httpx.SyncByteStream):
        def __iter__(self):
            for _ in range(1000):
                seen.append(1)
                yield b"x" * 16384

    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, stream=Body()))) as client:
        monkeypatch.setattr(_webfetch._http, "get_client", lambda *a, **k: client)
        reg = ToolRegistry()
        _webfetch.register(reg)
        assert "页面过大" in reg.get("fetch_url_text").fn("https://public.example")
    assert len(seen) < 140


def test_http_cache_has_fixed_policy_cardinality():
    from app.agents.tools import _http
    try:
        for i in range(100):
            _http.get_client(1 + i / 100)
        assert len(_http._CLIENTS) <= 20
    finally:
        _http.close_all()


def test_run_summary_and_event_pages(tmp_path):
    from fastapi.testclient import TestClient
    from app.modules.console.dashboard import create_app
    from app.agents.runtime.trace import TraceRecorder
    path = tmp_path / "traces.db"
    recorder = TraceRecorder(path)
    rid = recorder.begin_run("paged")
    for i in range(9):
        recorder.record(rid, "tool", {"i": i})
    assert "events" not in recorder.list_runs(-1)[0]
    client = TestClient(create_app(path))
    assert client.get("/api/runs?limit=-1").status_code == 422
    page = client.get(f"/api/runs/{rid}?event_limit=3").json()
    next_page = client.get(f"/api/runs/{rid}?event_limit=3&event_offset=3").json()
    assert len(page["events"]) == 3 and page["events_next_offset"] == 3
    assert page["events"][-1]["seq"] < next_page["events"][0]["seq"]
    recorder.close()


def test_local_services_deny_public_bind():
    from app.core.network.local_http import validate_local_bind
    from app.core.pet_control import PetControlServer
    with pytest.raises(ValueError):
        validate_local_bind("0.0.0.0")
    with pytest.raises(ValueError):
        PetControlServer(host="0.0.0.0")


def test_response_redacts_environment_credentials(tmp_path, monkeypatch):
    from app.modules.console import dashboard
    from fastapi.testclient import TestClient
    secret = "synthetic-environment-secret-12345"
    monkeypatch.setenv("TAVILY_API_KEY", secret)
    monkeypatch.setattr(dashboard, "_project_root", lambda: tmp_path)
    app = dashboard.create_app(tmp_path / "trace.db")

    @app.get("/probe")
    def probe():
        return {"error": secret}

    response = TestClient(app).get("/probe")
    assert response.status_code == 200 and secret not in response.text


def test_script_timeout_terminates_child_before_it_can_write(tmp_path, monkeypatch):
    import sys
    from app.agents.tools import _runner
    from app.agents.tools._core import ToolRegistry
    child = tmp_path / "child.py"
    marker = tmp_path / "late.txt"
    child.write_text("import time\nfrom pathlib import Path\ntime.sleep(2)\nPath('late.txt').write_text('alive')\n")
    parent = tmp_path / "parent.py"
    parent.write_text("import subprocess,sys,time\nsubprocess.Popen([sys.executable,'child.py'])\ntime.sleep(30)\n")
    monkeypatch.setattr(_runner, "_HOME", tmp_path)
    monkeypatch.setattr(_runner, "_command_for", lambda path: [sys.executable, str(path)])
    reg = ToolRegistry()
    _runner.register(reg)
    result = reg.get("run_script").fn(str(parent), timeout_s=1)
    assert "已终止脚本进程树" in result
    time.sleep(1.4)
    assert not marker.exists()


def test_incomplete_local_body_times_out_and_rejects_transfer_encoding(tmp_path):
    import http.client
    import socket
    import threading
    from app.core.network.local_http import LocalRequestHandler
    from app.core.pet_control import PetControlServer
    previous = LocalRequestHandler.body_timeout
    LocalRequestHandler.body_timeout = 0.15
    service = PetControlServer(port=0)
    service.start()
    try:
        with socket.create_connection(("127.0.0.1", service.port), timeout=2) as connection:
            connection.sendall((f"POST /settings HTTP/1.1\r\nHost: 127.0.0.1:{service.port}\r\nContent-Length: 100\r\n\r\n" + "{").encode())
            response = connection.recv(4096)
            assert b"400" in response
        client = http.client.HTTPConnection("127.0.0.1", service.port, timeout=2)
        client.request("POST", "/settings", body="{}", headers={"Transfer-Encoding": "chunked"})
        assert client.getresponse().status == 400
        client.close()
    finally:
        service.stop()
        LocalRequestHandler.body_timeout = previous


def test_bounded_server_releases_connection_slot():
    import socket
    import threading
    from app.core.network.local_http import BoundedHTTPServer, LocalRequestHandler

    class Server(BoundedHTTPServer):
        max_connections = 1

    server = Server(("127.0.0.1", 0), LocalRequestHandler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    first = socket.create_connection(server.server_address, timeout=2)
    first.sendall(b"GET /")
    try:
        time.sleep(0.05)
        assert not server._slots.acquire(blocking=False)
        with socket.create_connection(server.server_address, timeout=2) as second:
            assert second.recv(1) == b""
        first.close()
        for _ in range(30):
            if server._slots.acquire(blocking=False):
                server._slots.release()
                break
            time.sleep(0.01)
        else:
            pytest.fail("connection slot not released")
    finally:
        first.close()
        server.shutdown()
        server.server_close()


def test_public_stream_revalidates_redirect_and_embedded_audio(monkeypatch):
    from scripts.rvc import audio_source
    from app.core.network import public_http
    monkeypatch.setattr(public_http.socket, "getaddrinfo", lambda *a, **k: [(2, 1, 6, "", ("8.8.8.8", 80))])
    requests = []
    response = {"redirect": True}

    def handle(request):
        requests.append(request)
        if response["redirect"]:
            return httpx.Response(302, headers={"location": "http://127.0.0.1/private"})
        return httpx.Response(200, text='<audio src="http://127.0.0.1/private"></audio>')

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        monkeypatch.setattr(audio_source, "public_stream", lambda *a, **kw: public_http.public_stream(*a, **kw, client=client))
        for redirect in (True, False):
            response["redirect"] = redirect
            with pytest.raises(RuntimeError, match="私有"):
                audio_source.probe_audio("https://public.example")
    assert len(requests) == 2
    assert all(r.url.host == "8.8.8.8" for r in requests)


def test_stats_disk_work_does_not_block_event_loop(tmp_path, monkeypatch):
    import asyncio
    from app.agents.runtime.trace import TraceRecorder
    from app.modules.console import dashboard
    monkeypatch.setattr(dashboard, "_project_root", lambda: tmp_path)
    app = dashboard.create_app(tmp_path / "trace.db")

    def slow_stats(self):
        time.sleep(0.3)
        return {}

    monkeypatch.setattr(TraceRecorder, "stats", slow_stats)

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
            request = asyncio.create_task(client.get("/api/stats"))
            start = time.monotonic()
            await asyncio.sleep(0.03)
            assert time.monotonic() - start < 0.2
            assert (await request).status_code == 200

    asyncio.run(exercise())
