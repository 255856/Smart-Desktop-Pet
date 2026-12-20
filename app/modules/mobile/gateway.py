"""独立 FastAPI 入口。只向已配对的手机返回它自己的对话和公开状态。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import re
import socket
import threading
import time
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from starlette.concurrency import run_in_threadpool

from .service import MobileService, digest

PORT = 8767
LOCAL = f"http://localhost:{PORT}"
COOKIE = "__Host-pet_device"
STATIC = Path(__file__).parent / "static"
PUBLIC = {
    "index.html",
    "mobile.css",
    "mobile.js",
    "manifest.webmanifest",
    "sw.js",
    "icon-192.png",
    "icon-512.png",
}


def checked_origin(value):
    if value == LOCAL or re.fullmatch(r"https://[a-z0-9-]+\.[a-z0-9-]+\.ts\.net", value):
        return value
    raise ValueError("请填写本机的 Tailscale HTTPS 地址，或使用本机测试模式")


async def body(request, limit=65536):
    buf = bytearray()
    async for chunk in request.stream():
        if len(buf) + len(chunk) > limit:
            raise HTTPException(413, "请求过长")
        buf.extend(chunk)
    return buf


async def payload(request, *fields):
    try:
        obj = json.loads(await body(request))
        if (
            isinstance(obj, dict)
            and set(obj) == set(fields)
            and all(isinstance(v, str) for v in obj.values())
        ):
            return obj
    except (ValueError, RecursionError):
        pass
    raise HTTPException(400, "请求格式不正确")


def mobile_app(service: MobileService):
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    origin = checked_origin(service.origin)
    hostname = urlsplit(origin).netloc
    streams = set()
    portraits = set()
    recording = asyncio.Lock()

    @app.middleware("http")
    async def check(request, call_next):
        headers = request.headers
        if (
            not service.active
            or headers.get("host", "").lower() != hostname
            or headers.get("origin", origin) != origin
            or headers.get("sec-fetch-site") == "cross-site"
            and request.url.path.startswith("/api/")
            or request.method != "GET"
            and (headers.get("origin") != origin or headers.get("x-pet-mobile") != "1")
        ):
            return JSONResponse({"detail": "只允许指定地址的同源请求"}, status_code=403)
        if request.url.path.startswith("/api/") and request.url.path != "/api/pair":
            try:
                request.state.info = service.identify(request.cookies.get(COOKIE, ""))
            except HTTPException as exc:
                data = {"detail": exc.detail}
                if exc.status_code == 425 and request.url.path == "/api/me":
                    data["code"] = service.pending_code(request.cookies.get(COOKIE, ""))
                return JSONResponse(
                    data, status_code=exc.status_code, headers={"Cache-Control": "no-store"}
                )
        response = await call_next(request)
        response.headers.update(
            {
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
                "Content-Security-Policy": "default-src 'self'; img-src 'self' blob:; object-src 'none'; "
                "frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
                "Permissions-Policy": "camera=(),geolocation=(),microphone=(self)",
            }
        )
        return response

    @app.post("/api/pair")
    async def pair(request: Request):
        data = await payload(request, "key", "name")
        name = data["name"].strip()
        if not 1 <= len(name) <= 40 or not name.isprintable():
            raise HTTPException(400, "请填写设备名称，最长 40 字")
        attempt = request.headers.get("x-pet-pair-attempt", "")
        if attempt and not re.fullmatch(r"[0-9a-f]{32}", attempt):
            raise HTTPException(400, "配对请求无效，请刷新页面")
        token, code = service.pair(data["key"], name, attempt)
        response = JSONResponse({"code": code})
        response.set_cookie(
            COOKIE, token, httponly=True, secure=True, samesite="strict", max_age=30 * 86400, path="/"
        )
        return response

    @app.get("/api/me")
    def me(request: Request):
        info = request.state.info
        return {
            "device": info["name"],
            "options": info["options"],
            "state": service.bridge.state(),
            "revision": service.revision(info["id"]),
        }

    @app.get("/api/history")
    def history(request: Request, since: str = ""):
        device = request.state.info["id"]
        service.check(device, "sync")
        try:
            messages = service.bridge.history(device)
        except (TimeoutError, RuntimeError) as exc:
            raise HTTPException(503, "电脑聊天窗口暂时忙，正在重试同步") from exc
        service.check(device, "sync")
        version = digest(json.dumps(messages, ensure_ascii=False))
        if since == version:
            return {"revision": version}
        return {"messages": messages, "revision": version}

    @app.get("/api/runs")
    def runs(request: Request):
        return service.listing(request.state.info["id"])

    @app.post("/api/runs", status_code=202)
    async def start(request: Request):
        data = await payload(request, "request_id", "text")
        if (
            not re.fullmatch(r"[a-zA-Z0-9_-]{16,100}", data["request_id"])
            or not 1 <= len(data["text"].strip()) <= 16000
        ):
            raise HTTPException(400, "消息或请求标识无效")
        run = await run_in_threadpool(
            service.submit, request.state.info["id"], data["request_id"], data["text"].strip()
        )
        if not run:
            raise HTTPException(409, "上次提交结果不确定，请查看任务记录，不会重复执行")
        return {"run_id": run}

    @app.post("/api/runs/{run}/cancel")
    def cancel(request: Request, run: str):
        service.cancel(request.state.info["id"], run)
        return {"ok": True}

    @app.post("/api/runs/{run}/decision")
    async def decision(request: Request, run: str):
        data = await payload(request, "ticket", "choice")
        if data["choice"] not in ("approve", "reject"):
            raise HTTPException(400, "请选择允许或拒绝")
        service.decide(request.state.info["id"], run, data["ticket"], data["choice"] == "approve")
        return {"ok": True}

    @app.get("/api/runs/{run}/stream")
    async def stream(request: Request, run: str, after_seq: int = 0):
        device = request.state.info["id"]
        try:
            cursor = int(request.headers.get("last-event-id", after_seq))
        except ValueError:
            cursor = -1
        if not 0 <= cursor <= 8192:
            raise HTTPException(400, "无效的进度位置")
        first = service.page(device, run, cursor)
        if len(streams) >= 8:
            raise HTTPException(429, "连接过多，请稍后再试")
        marker = object()

        async def events():
            nonlocal cursor
            streams.add(marker)
            last = time.monotonic()
            batch = first
            try:
                while service.active:
                    service._device(device)
                    for seq, event in batch:
                        cursor = seq
                        yield f"id: {seq}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"
                        if event["type"] == "completed":
                            return
                        last = time.monotonic()
                    if time.monotonic() - last >= 15:
                        yield 'data: {"type":"heartbeat"}\n\n'
                        last = time.monotonic()
                    if len(batch) < 128:
                        await asyncio.sleep(0.25)
                    batch = service.page(device, run, cursor)
            except HTTPException:
                return
            finally:
                # 手机锁屏只会释放订阅，任务由桌宠持有。
                streams.discard(marker)

        return StreamingResponse(
            events(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"}
        )

    @app.post("/api/voice")
    async def transcribe(request: Request):
        device = request.state.info["id"]
        service.check(device, "voice")
        if recording.locked():
            raise HTTPException(409, "正在识别另一段语音")
        async with recording:
            audio = await body(request, 30 * 16000 * 2)
            if len(audio) < 3200 or len(audio) % 2:
                raise HTTPException(400, "语音太短")
            try:
                text = await run_in_threadpool(service.bridge.transcribe, audio)
            except Exception as exc:
                raise HTTPException(503, "请检查电脑上的本地语音输入设置和识别模型") from exc
        service.check(device, "voice")
        return {"text": text}

    @app.get("/api/portrait")
    def portrait(request: Request):
        device = request.state.info["id"]
        service.check(device, "mirror")
        frame = service.bridge.portrait()
        service.check(device, "mirror")
        if not frame:
            raise HTTPException(409, "请先在电脑显示 Live2D 桌宠")
        return Response(frame, media_type="image/webp" if frame.startswith(b"RIFF") else "image/png")

    @app.get("/api/portrait/stream")
    async def portrait_stream(request: Request):
        device = request.state.info["id"]
        service.check(device, "mirror")
        if len(portraits) >= 4:
            raise HTTPException(429, "当前角色画面连接过多")

        async def frames():
            if len(portraits) >= 4:
                return
            marker = object()
            portraits.add(marker)
            previous, sent = None, 0
            try:
                while service.active:
                    start = time.monotonic()
                    service.check(device, "mirror")
                    frame = await run_in_threadpool(service.bridge.portrait)
                    service.check(device, "mirror")
                    if not frame:
                        return
                    # 4 字节大端长度 + 透明 WebP 或 PNG。静止时每两秒保活一次。
                    if frame != previous or start - sent >= 2:
                        yield len(frame).to_bytes(4, "big") + frame
                        previous, sent = frame, start
                    await asyncio.sleep(max(0.01, 1 / 15 - (time.monotonic() - start)))
            except (HTTPException, TimeoutError, RuntimeError):
                return
            finally:
                portraits.discard(marker)

        return StreamingResponse(frames(), media_type="application/octet-stream",
                                 headers={"X-Accel-Buffering": "no"})

    @app.get("/")
    @app.get("/{asset}")
    async def static(asset: str = "index.html"):
        if asset not in PUBLIC:
            raise HTTPException(404)
        return FileResponse(
            STATIC / asset, media_type="application/manifest+json" if asset.endswith("webmanifest") else None
        )

    return app


class Gateway:
    """负责手机端入口生命周期。服务线程不阻塞 Qt 主循环。"""

    def __init__(self, directory, runtime, bridge):
        self.directory, self.runtime, self.bridge = directory, runtime, bridge
        self.service = self.server = self.thread = None

    def stop(self):
        if self.service:
            self.service.stop()
            self.server.should_exit = True
            self.bridge.reset_animation()

    def manage(self, params):
        action = params.get("op", "status")
        if action == "stop":
            self.stop()
        if self.thread and not self.thread.is_alive():
            self.service = None
        if action == "start":
            if self.service:
                raise ValueError("入口已开启或正在关闭，请稍后刷新")
            address = str(params.get("origin") or "").strip().rstrip("/").lower()
            if params.get("mode") == "local":
                if address and address != LOCAL:
                    raise ValueError("仅本机试用时不能指定私网地址")
                address = LOCAL
            if not address:
                raise ValueError("未指定私网地址，请刷新控制台后选择「开启手机连接」或「仅本机试用」")
            origin = checked_origin(address)
            import uvicorn

            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                sock.bind(("127.0.0.1", PORT))
                service = MobileService(self.directory, self.runtime, self.bridge, origin)
                config = uvicorn.Config(
                    mobile_app(service),
                    access_log=False,
                    log_config=None,
                    proxy_headers=False,
                    ws="none",
                    timeout_graceful_shutdown=2,
                )
                self.server = uvicorn.Server(config)
                self.service = service

                def serve():
                    try:
                        self.server.run(sockets=[sock])
                    finally:
                        service.close()
                        sock.close()

                self.thread = threading.Thread(target=serve, name="mobile-gateway", daemon=True)
                self.thread.start()
            except BaseException:
                sock.close()
                self.service = None
                raise
            action = "status"
        if not self.service or not self.service.active:
            return {"ok": True, "enabled": False}
        return self.service.admin(action, params.get("device", ""), params.get("options", []))
