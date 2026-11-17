"""把桌面入口的页面切换发送给已经打开的控制台。"""
from __future__ import annotations

import asyncio
import uuid
from fastapi import HTTPException, WebSocket, WebSocketDisconnect

from app.core.network.local_http import local_request_error

PAGES = frozenset({"today", "settings", "inbox", "memory", "voice", "runs", "health",
                   "cost", "tools", "decision", "config", "state"})


def register_navigation_routes(app):
    clients, pending = {}, {}

    @app.websocket("/api/desktop/navigation")
    async def navigation(socket: WebSocket):
        if not socket.headers.get("origin") or local_request_error(
                socket.headers, test_client=bool(socket.client and socket.client.host == "testclient")):
            await socket.close(code=1008)
            return
        await socket.accept()
        client_id = uuid.uuid4().hex
        clients[client_id] = socket
        try:
            await socket.send_json({"type": "ready"})
            while True:
                message = await socket.receive_json()
                if not isinstance(message, dict):
                    continue
                if message.get("type") == "active":
                    clients.pop(client_id, None)
                    clients[client_id] = socket
                elif message.get("type") == "ack":
                    entry = pending.get(str(message.get("id", "")))
                    if entry and entry[0] == client_id and not entry[1].done():
                        entry[1].set_result(True)
        except (WebSocketDisconnect, ValueError, RuntimeError):
            pass
        finally:
            clients.pop(client_id, None)
            for owner, future in list(pending.values()):
                if owner == client_id and not future.done():
                    future.set_result(False)

    @app.post("/api/desktop/navigate")
    async def navigate(payload: dict):
        page = payload.get("page", "today")
        if page is None or page == "":
            page = "today"
        if not isinstance(page, str) or page not in PAGES:
            raise HTTPException(400, "页面不存在")
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 1.0
        for client_id, socket in reversed(list(clients.items())):
            remaining = deadline - loop.time()
            if remaining <= 0:
                break
            request_id = uuid.uuid4().hex
            future = asyncio.get_running_loop().create_future()
            pending[request_id] = (client_id, future)
            try:
                async def deliver():
                    await socket.send_json({"type": "navigate", "page": page, "id": request_id})
                    return await future
                if await asyncio.wait_for(deliver(), timeout=min(.5, remaining)):
                    return {"reused": True}
            except (asyncio.TimeoutError, OSError, RuntimeError, WebSocketDisconnect):
                clients.pop(client_id, None)
            finally:
                pending.pop(request_id, None)
        return {"reused": False}
