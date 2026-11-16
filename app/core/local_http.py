"""本地 HTTP 服务的请求来源校验。"""
from __future__ import annotations

from urllib.parse import urlsplit
import ipaddress
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def validate_local_bind(host):
    """服务只信任本机进程；公开监听必须另行实现认证后才能启用。"""
    try:
        local = host == "localhost" or ipaddress.ip_address(host).is_loopback
    except ValueError:
        local = False
    if not local:
        raise ValueError("本地服务仅允许绑定回环地址")


class BoundedHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    max_connections = 32

    def __init__(self, address, handler, **kwargs):
        validate_local_bind(address[0])
        self._slots = threading.BoundedSemaphore(self.max_connections)
        super().__init__(address, handler, **kwargs)

    def process_request(self, request, client_address):
        if not self._slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()


class LocalRequestHandler(BaseHTTPRequestHandler):
    header_timeout = 5.0
    body_timeout = 10.0

    def setup(self):
        super().setup()
        self.connection.settimeout(self.header_timeout)

    def read_body(self, maximum):
        self.close_connection = True
        if self.headers.get("transfer-encoding") is not None:
            raise ValueError("不支持 Transfer-Encoding")
        lengths = self.headers.get_all("content-length", [])
        if len(lengths) > 1:
            raise ValueError("重复的 Content-Length")
        length = int(self.headers.get("content-length") or 0)
        if not 0 <= length <= maximum:
            raise ValueError("请求体长度无效或过大")
        deadline, body = time.monotonic() + self.body_timeout, bytearray()
        while len(body) < length:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("读取请求超时")
            self.connection.settimeout(min(2.0, remaining))
            part = self.rfile.read1(min(65536, length - len(body)))
            if not part:
                raise ValueError("请求体不完整")
            body.extend(part)
        return bytes(body)


def _authority(value: str, scheme: str = "http") -> tuple[str, int] | None:
    try:
        url = urlsplit(f"{scheme}://{value}")
        if (url.username is not None or url.password is not None
                or url.path or url.query or url.fragment or not url.hostname):
            return None
        return url.hostname.lower(), url.port or (443 if scheme == "https" else 80)
    except (TypeError, ValueError):
        return None


def local_request_error(headers, *, test_client: bool = False) -> str:
    """只接受本机 Host；浏览器请求还须与服务同源。"""
    authority = _authority(headers.get("host", ""))
    hosts = {"127.0.0.1", "localhost", "::1"}
    if test_client:
        hosts.add("testserver")
    if authority is None or authority[0] not in hosts:
        return "拒绝非本机 Host"
    origin = headers.get("origin")
    if origin is not None:
        try:
            parsed = urlsplit(origin)
        except ValueError:
            return "拒绝无效的请求来源"
        if (parsed.scheme != "http" or parsed.path or parsed.query or parsed.fragment
                or _authority(parsed.netloc, parsed.scheme) != authority):
            return "拒绝跨来源请求"
    if headers.get("sec-fetch-site", "").lower() == "cross-site":
        return "拒绝跨站请求"
    return ""
