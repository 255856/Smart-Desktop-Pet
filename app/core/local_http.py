"""本地 HTTP 服务的请求来源校验。"""
from __future__ import annotations

from urllib.parse import urlsplit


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
