"""公网 HTTP：校验全部 DNS 结果，固定 IP，并逐跳校验重定向。"""
from __future__ import annotations

import ipaddress
import socket
import time
from contextlib import contextmanager

import httpx


def resolve_public_address(url: httpx.URL) -> str:
    if url.scheme not in ("http", "https") or not url.host or url.userinfo:
        raise ValueError("仅支持不含用户信息的 HTTP/HTTPS 公网地址")
    try:
        addresses = [str(ipaddress.ip_address(url.host))]
    except ValueError:
        try:
            records = socket.getaddrinfo(
                url.host, url.port or (443 if url.scheme == "https" else 80),
                type=socket.SOCK_STREAM,
            )
        except (OSError, UnicodeError) as error:
            raise ValueError("域名解析失败") from error
        addresses = list(dict.fromkeys(record[4][0] for record in records))
    if not addresses:
        raise ValueError("域名没有可用地址")
    for address in addresses:
        parsed = ipaddress.ip_address(address)
        if not parsed.is_global or parsed.is_multicast:
            raise ValueError("域名解析到私有 / 环回 / 保留地址，已拒")
    return addresses[0]


@contextmanager
def public_stream(raw_url, *, headers=None, deadline, timeout=15.0, client=None,
                  resolve=resolve_public_address, check=lambda: None):
    url = httpx.URL(raw_url)
    owned = client is None
    client = client or httpx.Client(trust_env=False, follow_redirects=False)
    response = None
    try:
        for hop in range(6):
            check()
            address = resolve(url)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ValueError("抓取超时")
            request = client.build_request(
                "GET", url.copy_with(host=address),
                headers={**(headers or {}), "Host": url.netloc.decode("ascii"),
                         "Connection": "close"},
                extensions={"sni_hostname": url.host},
                timeout=max(0.001, min(timeout, remaining)),
            )
            # 固定 IP 后 cookie 域不再代表原站；禁止跨站传递和复用 TLS 连接。
            request.headers.pop("cookie", None)
            response = client.send(request, stream=True, follow_redirects=False)
            if response.status_code not in (301, 302, 303, 307, 308):
                response.raise_for_status()
                yield response, str(url)
                return
            location = response.headers.get("location")
            response.close()
            if not location:
                raise ValueError("网页重定向缺少目标地址")
            if hop == 5:
                raise ValueError("网页重定向次数过多")
            url = url.join(location)
    finally:
        if response is not None:
            response.close()
        if owned:
            client.close()
