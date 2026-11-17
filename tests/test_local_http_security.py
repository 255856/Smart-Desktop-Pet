"""本地服务须拒绝跨站写入和伪造 Host。"""
import http.client
import json
import threading
from http.server import ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from app.core.network.local_http import local_request_error


@pytest.mark.parametrize("host", ["127.0.0.1:8790", "localhost:8790", "[::1]:8790"])
def test_native_and_same_origin_requests_are_allowed(host):
    assert not local_request_error({"host": host})
    assert not local_request_error({"host": host, "origin": f"http://{host}"})


@pytest.mark.parametrize("headers", [
    {"host": "attacker.example:8790"},
    {"host": "127.0.0.1:8790", "origin": "https://attacker.example"},
    {"host": "127.0.0.1:8790", "origin": "null"},
    {"host": "127.0.0.1:8790", "origin": "http://127.0.0.1:3000"},
    {"host": "127.0.0.1:8790", "origin": "http://user@127.0.0.1:8790"},
    {"host": "127.0.0.1:8790", "sec-fetch-site": "cross-site"},
    {"host": "127.0.0.1:invalid"},
    {"host": "testserver"},
])
def test_foreign_and_malformed_sources_are_denied(headers):
    assert local_request_error(headers)


@pytest.fixture(params=["control", "memory"])
def local_service(request):
    calls = []
    if request.param == "control":
        from app.core.pet_control import PetControlServer
        service = PetControlServer(
            port=0, update_settings=lambda changes: calls.append(changes) or {"ok": True},
        )
        assert service.start()
        port, path, payload = service.port, "/settings", {"changes": {"scale": 1}}
        stop = service.stop
    else:
        from memory_sidecar.server import make_handler
        store = SimpleNamespace(delete=lambda ids: calls.append(ids) or len(ids))
        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(store))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        port, path, payload = server.server_port, "/delete", {"ids": ["synthetic"]}

        def stop():
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)

    yield port, path, payload, calls
    stop()


def _post(port, path, payload, headers):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        connection.request("POST", path, json.dumps(payload), headers)
        response = connection.getresponse()
        response.read()
        return response.status
    finally:
        connection.close()


def test_services_block_web_attack_before_mutation(local_service):
    port, path, payload, calls = local_service
    assert _post(port, path, payload, {"Origin": "https://attacker.example"}) == 403
    assert _post(port, path, payload, {"Host": f"attacker.example:{port}"}) == 403
    assert not calls
    assert _post(port, path, payload, {}) == 200
    assert len(calls) == 1


def test_dashboard_rejects_web_attack_before_proxying(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from app.modules.console import dashboard
    calls = []
    monkeypatch.setattr(dashboard, "_project_root", lambda: tmp_path)
    app = dashboard.create_app(str(tmp_path / "traces.db"), "")

    @app.post("/security-probe")
    def mutate():
        calls.append(True)
        return {"ok": True}

    client = TestClient(app)
    assert client.post("/security-probe", headers={"Origin": "https://attacker.example"}).status_code == 403
    assert client.post("/security-probe", headers={"Host": "attacker.example"}).status_code == 403
    assert not calls
    assert client.post("/security-probe").status_code == 200
    assert calls == [True]
