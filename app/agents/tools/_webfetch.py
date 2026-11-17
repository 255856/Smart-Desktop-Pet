"""URL 正文提取：抓 HTML + 用 readability-lxml 抽主文。host 走白名单校验。"""
from __future__ import annotations

import logging
import time

import httpx

from . import _http
from ._core import ToolRegistry
from app.core.network.public_http import public_stream, resolve_public_address as _resolve_public_address
from ._decorator import tool

log = logging.getLogger(__name__)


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
            deadline = time.monotonic() + 15.0
            c = _http.get_client(15.0, follow_redirects=False, trust_env=False)
            with public_stream(
                url, client=c, deadline=deadline, resolve=_resolve_public_address,
                headers={"User-Agent": "Mozilla/5.0 (Smart-Desktop-Pet)"},
            ) as (response, _):
                chunks, received = [], 0
                for chunk in response.iter_bytes(16384):
                    received += len(chunk)
                    if received > 2 * 1024 * 1024 or time.monotonic() >= deadline:
                        raise ValueError("页面过大或抓取超时")
                    chunks.append(chunk)
                if time.monotonic() >= deadline:
                    raise ValueError("抓取超时")
                html = b"".join(chunks).decode(response.encoding or "utf-8", "replace")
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
