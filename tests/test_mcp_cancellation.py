import asyncio
import sys
import threading

import pytest

from app.core.file_scan import cancel_check
from app.infra.mcp.protocol import MCPServerConfig, MCPStdioClient


def test_cancel_and_timeout_do_not_consume_next_response(tmp_path):
    script = tmp_path / "server.py"
    script.write_text('''import json, sys
pending = None
for line in sys.stdin:
    m = json.loads(line)
    method = m.get("method")
    if method == "notifications/cancelled":
        if pending is not None:
            print(json.dumps({"id": pending, "result": {"content": [{"type":"text", "text":"cancelled"}]}}), flush=True)
            pending = None
        continue
    if "id" not in m:
        continue
    if method == "tools/call" and m["params"]["name"] == "slow":
        pending = m["id"]
        continue
    print(json.dumps({"id":m["id"], "result":{"content":[{"type":"text","text":"next response"}]}}), flush=True)
''', encoding="utf-8")

    async def drive():
        client = MCPStdioClient(MCPServerConfig("test", sys.executable, [str(script)]))
        await client.start()
        stopped = threading.Event()
        token = cancel_check.set(stopped.is_set)
        try:
            task = asyncio.create_task(client.call_tool("slow", {}))
            await asyncio.sleep(0.2)
            stopped.set()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, 2)
            stopped.clear()
            assert await client.call_tool("next", {}) == "next response"
            with pytest.raises(TimeoutError):
                await client.call_tool("slow", {}, timeout=0.2)
            assert await client.call_tool("next", {}) == "next response"
        finally:
            cancel_check.reset(token)
            await client.stop()

    asyncio.run(drive())
