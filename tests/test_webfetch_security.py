import socket

import httpx
import pytest

from app.agents.tools import _webfetch
from app.core.network import public_http
from app.agents.tools._core import ToolRegistry


@pytest.fixture
def fetch(monkeypatch):
    registry = ToolRegistry()
    _webfetch.register(registry)
    monkeypatch.setattr(
        public_http.socket, "getaddrinfo",
        lambda *args, **kwargs: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443)),
        ],
    )
    return registry.get("fetch_url_text").fn


def test_redirect_to_loopback_is_rejected(fetch, monkeypatch):
    requests = []

    def handle(request):
        requests.append(request)
        return httpx.Response(302, headers={"location": "http://127.0.0.1:8788/list"})

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        monkeypatch.setattr(_webfetch._http, "get_client", lambda *args, **kwargs: client)
        result = fetch("https://public.example/start")

    assert result.startswith("错误")
    assert len(requests) == 1
    assert requests[0].url.host == "8.8.8.8"
    assert requests[0].headers["host"] == "public.example"
    assert requests[0].extensions["sni_hostname"] == "public.example"


def test_relative_redirect_keeps_original_host(fetch, monkeypatch):
    requests = []

    def handle(request):
        requests.append(request)
        if request.url.path == "/start":
            return httpx.Response(302, headers={"location": "/article"})
        return httpx.Response(200, text="<p>PUBLIC ARTICLE</p>")

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        monkeypatch.setattr(_webfetch._http, "get_client", lambda *args, **kwargs: client)
        result = fetch("https://public.example/start")

    assert "PUBLIC ARTICLE" in result
    assert [request.url.path for request in requests] == ["/start", "/article"]
    assert all(request.headers["host"] == "public.example" for request in requests)


def test_mixed_public_and_private_dns_is_rejected(fetch, monkeypatch):
    monkeypatch.setattr(
        public_http.socket, "getaddrinfo",
        lambda *args, **kwargs: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443)),
            (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("::1", 443, 0, 0)),
        ],
    )
    requests = []
    with httpx.Client(transport=httpx.MockTransport(
        lambda request: requests.append(request) or httpx.Response(200, text="unsafe"),
    )) as client:
        monkeypatch.setattr(_webfetch._http, "get_client", lambda *args, **kwargs: client)
        result = fetch("https://public.example")

    assert result.startswith("错误")
    assert not requests


def test_redirect_loop_is_bounded(fetch, monkeypatch):
    requests = []

    def handle(request):
        requests.append(request)
        return httpx.Response(302, headers={"location": "/again"})

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        monkeypatch.setattr(_webfetch._http, "get_client", lambda *args, **kwargs: client)
        result = fetch("https://public.example")

    assert "重定向次数过多" in result
    assert len(requests) == 6


def test_cross_host_redirect_isolates_connections_and_cookies(fetch, monkeypatch):
    requests = []
    options = []
    original_client = httpx.Client
    monkeypatch.setattr(_webfetch._http, "_CLIENTS", {})

    def handle(request):
        requests.append(request)
        if request.headers["host"] == "first.example":
            return httpx.Response(302, headers={
                "location": "https://second.example/article",
                "set-cookie": "session=first-host; Path=/",
            })
        return httpx.Response(200, text="<p>SECOND ARTICLE</p>")

    def make_client(*args, **kwargs):
        options.append(kwargs)
        return original_client(*args, transport=httpx.MockTransport(handle), **kwargs)

    monkeypatch.setattr(_webfetch._http.httpx, "Client", make_client)
    try:
        result = fetch("https://first.example/start")
    finally:
        _webfetch._http.close_all()

    assert "SECOND ARTICLE" in result
    assert len(options) == 1
    assert all(option["trust_env"] is False for option in options)
    assert all(option["follow_redirects"] is False for option in options)
    assert [request.url.host for request in requests] == ["8.8.8.8", "8.8.8.8"]
    assert [request.headers["host"] for request in requests] == ["first.example", "second.example"]
    assert requests[1].extensions["sni_hostname"] == "second.example"
    assert "cookie" not in requests[1].headers
