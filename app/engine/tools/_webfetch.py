"""URL 正文提取：抓 HTML + 用 readability-lxml 抽主文。host 走白名单校验。"""
from __future__ import annotations

import ipaddress
import logging
import socket

import httpx

from . import _http
from ._core import ToolRegistry, is_safe_url
from ._decorator import tool

log = logging.getLogger(__name__)


def _resolve_public_address(url: httpx.URL) -> str:
    """校验全部解析地址，并返回本次连接使用的公网 IP。"""
    if not is_safe_url(str(url)):
        raise ValueError("host 在私有 / 环回 / 保留地址段，已拒")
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


def register(reg: ToolRegistry) -> None:
    """注册 fetch_url 工具。"""

    @tool(
        description="抓取 URL 正文（readability-lxml 提取主文）。"
                    "host 校验：先黑名单 → IP 校验 → 域名 DNS 二次解析 → 防 DNS rebinding。"
                    "区别 web_search（搜关键词）：本工具拿单页正文。",
        parameters={"type": "object",
                    "properties": {
                        "url": {"type": "string", "description": "目标 URL"},
                        "max_chars": {"type": "integer", "minimum": 200, "maximum": 20000,
                                      "description": "最大字符数，默认 4000"},
                    },
                    "required": ["url"]},
    )
    def fetch_url_text(url: str, max_chars: int = 4000) -> str:
        """抓 URL 主文（readability-lxml）。host 先白名单校验，再 DNS 解析二次校验。"""
        if not url or not url.strip():
            return "错误：url 不能为空"
        try:
            current_url = httpx.URL(url)
            for redirect_count in range(6):
                if current_url.scheme not in ("http", "https"):
                    return "错误：仅支持 http/https"
                address = _resolve_public_address(current_url)
                c = _http.get_client(
                    15.0, follow_redirects=False, trust_env=False,
                    headers={"User-Agent": "Mozilla/5.0 (Smart-Desktop-Pet)",
                             "Host": current_url.netloc.decode("ascii")},
                )
                response = c.get(
                    current_url.copy_with(host=address),
                    headers={"Host": current_url.netloc.decode("ascii")},
                    extensions={"sni_hostname": current_url.host},
                    follow_redirects=False,
                )
                if response.status_code in (301, 302, 303, 307, 308):
                    if redirect_count == 5:
                        return "错误：网页重定向次数过多"
                    location = response.headers.get("location")
                    if not location:
                        return "错误：网页重定向缺少目标地址"
                    current_url = current_url.join(location)
                    continue
                response.raise_for_status()
                html = response.text
                break
        except (httpx.HTTPError, httpx.InvalidURL, ValueError) as e:
            return f"错误：抓取失败：{e}"
        # readability 提取
        try:
            from readability import Document
            doc = Document(html)
            text = doc.summary()
        except ImportError:
            # 没装 readability：粗暴去 HTML
            log.warning("readability-lxml 未安装，回退到正则去标签")
            import re
            text = re.sub(r"<script.*?</script>|<style.*?</style>", "", html,
                          flags=re.DOTALL | re.IGNORECASE)
            text = re.sub(r"<[^>]+>", " ", text)
            text = re.sub(r"\s+", " ", text).strip()
        except Exception as e:  # noqa: BLE001
            log.warning("readability 失败：%s", e)
            import re
            text = re.sub(r"<[^>]+>", " ", html)
            text = re.sub(r"\s+", " ", text).strip()
        if not text:
            return "错误：未抓到正文（可能页面是 JS 渲染）"
        max_chars = max(200, min(int(max_chars if max_chars else 4000), 20000))
        if len(text) > max_chars:
            text = text[:max_chars] + f"\n\n...(截断，原文 {len(text)} 字)"
        return text

    reg.register(fetch_url_text)


__all__ = ["register"]
