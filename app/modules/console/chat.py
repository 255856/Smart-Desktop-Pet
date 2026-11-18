"""同源演示页聊天：只转发应用持有的请求，不创建 Agent 或状态。"""
from __future__ import annotations

import asyncio
import json

from fastapi import HTTPException, Request
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool


def register_chat_routes(app, control):
    streams = set()

    def checked(result):
        if not result.get("ok"):
            raise HTTPException(503, str(result.get("error", "桌宠未连接")))
        return result

    async def submit(request):
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > 65536:
                raise HTTPException(413, "消息过长")
        try:
            payload = json.loads(body)
        except (ValueError, UnicodeError):
            raise HTTPException(400, "消息格式无效") from None
        if not isinstance(payload, dict) or set(payload) != {"thread_id", "request_id", "text"}:
            raise HTTPException(400, "只接受会话标识、请求标识和消息")
        for key, limit in (("thread_id", 100), ("request_id", 128), ("text", 16000)):
            value = payload[key]
            if not isinstance(value, str) or not value.strip() or len(value) > limit:
                raise HTTPException(400, "消息或标识长度无效")
        return checked(await run_in_threadpool(control().submit_chat, payload))

    async def stream(run_id, request, after_seq=0):
        if after_seq < 0:
            raise HTTPException(400, "事件游标无效")
        if run_id in streams or len(streams) >= 4:
            raise HTTPException(409, "该请求已在连接或连接数达到上限")
        streams.add(run_id)
        try:
            first = checked(await run_in_threadpool(control().chat_run, run_id, after_seq))
        except BaseException:
            streams.discard(run_id)
            raise

        async def events():
            cursor, result, completed = after_seq, first, False
            try:
                while True:
                    if await request.is_disconnected():
                        return
                    for event in result.get("events", []):
                        seq = int(event.get("payload", {}).get("seq", 0))
                        if seq <= cursor:
                            continue
                        cursor = seq
                        yield "data: " + json.dumps(event, ensure_ascii=False) + "\n\n"
                        if event.get("kind") == "completed":
                            completed = True
                    if completed or (result.get("status") != "running" and not result.get("has_more")):
                        completed = True
                        return
                    if not result.get("has_more"):
                        await asyncio.sleep(0.1)
                    result = checked(await run_in_threadpool(control().chat_run, run_id, cursor))
            finally:
                streams.discard(run_id)
                if not completed:
                    # disconnect 已取消当前 task，shield 保证取消操作仍能送到桌面。
                    await asyncio.shield(run_in_threadpool(control().cancel_chat, run_id))
        return StreamingResponse(events(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    @app.post("/api/chat/runs")
    async def start(request: Request):
        return await submit(request)

    @app.post("/api/chat/runs/stream")
    async def start_stream(request: Request):
        result = await submit(request)
        return await stream(result["run_id"], request)

    @app.get("/api/chat/runs/{run_id}/stream")
    async def resume(run_id: str, request: Request, after_seq: int = 0):
        return await stream(run_id, request, after_seq)

    @app.get("/api/chat/runs/{run_id}")
    def status(run_id: str, after_seq: int = 0):
        return checked(control().chat_run(run_id, after_seq))

    @app.post("/api/chat/runs/{run_id}/cancel")
    def cancel(run_id: str):
        return checked(control().cancel_chat(run_id))

    @app.get("/api/chat/state")
    def state():
        return checked(control().chat_state())
