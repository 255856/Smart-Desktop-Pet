"""邮箱配置、缓存和发件箱接口。"""
from __future__ import annotations

from pathlib import Path

from fastapi import HTTPException
from fastapi.responses import Response

from app.modules.mail.service import MailService


def register_mail_routes(app, data_dir, notifications):
    service = MailService(data_dir, notifications)
    app.state.mail_service = service

    @app.middleware("http")
    async def no_mail_cache(request, call_next):
        response = await call_next(request)
        if request.url.path.startswith("/api/mail/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    def call(function, *args, **kwargs):
        try:
            return function(*args, **kwargs)
        except Exception as exc:
            raise HTTPException(400 if isinstance(exc, ValueError) else 502, service.error(exc)) from None

    @app.get("/static/mail.js")
    def mail_js():
        return Response((Path(__file__).parents[1] / "console" / "static" / "mail.js").read_text("utf-8"), media_type="text/javascript")

    @app.get("/api/mail/status")
    def status():
        return call(service.status)

    @app.post("/api/mail/account")
    def save(payload: dict):
        return call(service.save, payload)

    @app.post("/api/mail/disconnect")
    def disconnect():
        call(service.disconnect)
        return {"ok": True}

    @app.post("/api/mail/test")
    def test():
        return call(service.test)

    @app.post("/api/mail/sync")
    def sync():
        return call(service.request_sync)

    @app.get("/api/mail/messages")
    def messages(folder: str = "inbox", search: str = "", offset: int = 0):
        return call(service.list, folder=folder, search=search[:300], offset=offset)

    @app.get("/api/mail/messages/{mid}")
    def message(mid: str):
        data = call(service.message, mid)
        data.pop("raw", None)
        return data

    @app.post("/api/mail/messages/{mid}/read")
    def read(mid: str):
        call(service.read, mid)
        return {"ok": True}

    @app.get("/api/mail/messages/{mid}/attachments/{index}")
    def file(mid: str, index: int):
        from urllib.parse import quote
        name, content = call(service.file, mid, index)
        return Response(content, media_type="application/octet-stream", headers={
            "Content-Disposition": "attachment; filename*=UTF-8''" + quote(name),
            "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})

    @app.post("/api/mail/send")
    def send(payload: dict):
        return call(service.send, payload)

    @app.get("/api/mail/outbox/{mid}")
    def sent(mid: str):
        return call(service.sent, mid)

    return service
