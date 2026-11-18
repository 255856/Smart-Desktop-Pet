"""两条后端路径的 usage 事件测试（全部离线，不需要 API Key、不发网络包）。

- 轻量路径: 用 httpx.MockTransport 把 HTTP 层打桩, 驱动 LLMClient.chat_stream,
  断言它真的抛出了 usage 事件（以前只写不抛 → 无工具纯聊天 token 永远是 0）。
- 标准路径: 用假的 astream 驱动 LangChainAgent._astream_with_retry,
  断言 usage 事件形状跟轻量路径完全一致。
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx

from app.agents.llm.response import (ChatMessage, UsageEvent)
from app.core.configuration.config import LLMConfig


_SSE = (
    'data: {"choices":[{"delta":{"content":"你好"}}]}\n'
    "\n"
    'data: {"choices":[{"delta":{"content":"呀"}}]}\n'
    "\n"
    'data: {"choices":[],"usage":{"prompt_tokens":120,"completion_tokens":7,'
    '"total_tokens":127,"prompt_tokens_details":{"cached_tokens":100}}}\n'
    "\n"
    "data: [DONE]\n"
    "\n"
)

#: 两条路径都必须有的载荷键
USAGE_KEYS = {
    "prompt_tokens",
    "completion_tokens",
    "total_tokens",
    "cache_hit_tokens",
    "cache_miss_tokens",
    "cache_write_tokens",
    "got_real",
    "cache_hit_rate",
}


def _handler(request: httpx.Request) -> httpx.Response:
    """打桩的 HTTP 层：一个包都不发出去。"""
    return httpx.Response(200, content=_SSE.encode("utf-8"))


def _rows(path):
    return [json.loads(line) for line in
            path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _use_tmp_ledger(monkeypatch, tmp_path):
    from app.agents.llm import token_ledger
    path = tmp_path / "token-usage.jsonl"
    monkeypatch.setattr(token_ledger, "_SINGLETON",
                        token_ledger.TokenLedger(path))
    return path




def test_standard_path_yields_the_same_usage_shape(tmp_path, monkeypatch):
    """B2: 标准（LangChain）路径的 usage 事件形状跟轻量路径一致。"""
    from langchain_core.messages import AIMessageChunk

    from app.agents.runtime.langchain_agent import LangChainAgent

    ledger_path = _use_tmp_ledger(monkeypatch, tmp_path)

    class _FakeAgent:
        async def astream(self, input_payload, config=None, stream_mode=None):
            yield (AIMessageChunk(content="你好", usage_metadata={
                "input_tokens": 120,
                "output_tokens": 7,
                "total_tokens": 127,
                "input_token_details": {"cache_read": 100, "cache_creation": 0},
            }), {})

    class _Stub:
        _agent = _FakeAgent()
        llm_cfg = LLMConfig(model="test-model")

    async def _run():
        events = []
        async for ev in LangChainAgent._astream_with_retry(_Stub(), {}, {}, None):
            events.append(ev)
        return events

    events = asyncio.run(_run())
    usage_events = [ev for ev in events if isinstance(ev, UsageEvent)]
    assert len(usage_events) == 1
    payload = usage_events[0].payload
    assert payload["event"] == "usage"
    assert payload["prompt_tokens"] == 120
    assert payload["completion_tokens"] == 7
    assert payload["total_tokens"] == 127
    assert payload["cache_hit_tokens"] == 100
    assert payload["cache_miss_tokens"] == 20
    assert set(payload.keys()) == USAGE_KEYS | {"event"}
    assert usage_events[0][0] == "meta"

    # 台账也收到了（backend=standard）
    rows = _rows(ledger_path)
    assert len(rows) == 1
    assert rows[0]["backend"] == "standard"
    assert rows[0]["cache_hit_tokens"] == 100




def test_default_ledger_file_is_created_and_populated():
    """台账文件会被创建并写进一行。

    测试会话里台账路径被 DESKTOP_PET_TOKEN_LEDGER 覆盖到临时文件 ——
    仓库的 data/token-usage.jsonl 是 0.5 的基线测量文件，测试不许碰它。
    """
    from app.agents.llm import token_ledger

    usage = {
        "prompt_tokens": 120,
        "completion_tokens": 7,
        "total_tokens": 127,
        "cache_hit_tokens": 100,
        "cache_miss_tokens": 20,
        "cache_write_tokens": 0,
        "got_real": True,
        "cache_hit_rate": round(100 / 120, 4),
    }
    ok = token_ledger.record_usage(
        usage, backend="lightweight", model="test-model",
        session_id="test:default-ledger", request_index=1)
    assert ok is True

    path = token_ledger.default_ledger_path()
    assert path.is_file()
    # 不是仓库里的基线测量文件
    repo_ledger = (Path(__file__).resolve().parents[2]
                   / "data" / "token-usage.jsonl")
    assert path != repo_ledger, "测试不许写仓库里的基线台账文件"
    # 台账里这个 key 折叠后只有一条（重复到达 → 覆盖，不累加）
    summary = token_ledger.get_ledger().summary("test:default-ledger")
    assert summary["requests"] == 1
    assert summary["prompt_tokens"] == 120
    assert summary["cache_hit_tokens"] == 100
    assert summary["cache_miss_tokens"] == 20
    assert summary["by_backend"]["lightweight"]["prompt_tokens"] == 120
