import http.client
from contextlib import closing
import threading

import pytest

from docs.demo.serve import DemoHandler, ThreadedServer


@pytest.fixture
def demo(tmp_path):
    (tmp_path / "index.html").write_text("demo", encoding="utf-8")
    class Handler(DemoHandler):
        server_root = tmp_path
        allowed_origins = DemoHandler.allowed_origins | {"https://trusted.example"}
    server = ThreadedServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server.server_port
    server.shutdown()
    server.server_close()
    thread.join(2)


@pytest.mark.parametrize("origin,allowed", [
    ("https://255856.github.io", True), ("http://127.0.0.1:8765", True),
    ("http://localhost:5000", True), ("https://trusted.example", True),
    ("https://evil.example", False), ("http://localhost.evil.example", False),
    ("http://evil@localhost:80", False), ("null", False),
])
def test_real_http_origin_and_preflight(demo, origin, allowed):
    with closing(http.client.HTTPConnection("127.0.0.1", demo, timeout=2)) as conn:
        for method in ("GET", "HEAD", "OPTIONS"):
            conn.request(method, "/index.html", headers={"Origin": origin})
            response = conn.getresponse()
            assert response.status == ((204 if method == "OPTIONS" else 200) if allowed else 403)
            assert response.getheader("Access-Control-Allow-Origin") == (origin if allowed else None)
            response.read()


def test_native_requests_and_model_index(demo):
    with closing(http.client.HTTPConnection("127.0.0.1", demo, timeout=2)) as conn:
        conn.request("GET", "/")
        response = conn.getresponse()
        assert response.status == 200
        assert response.getheader("Access-Control-Allow-Origin") is None
        assert response.read() == b"demo"
