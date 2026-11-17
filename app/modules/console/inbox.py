"""控制台首页和应用通知接口。"""
from __future__ import annotations

from pathlib import Path
from typing import Optional

from fastapi import HTTPException
from fastapi.responses import Response

from app.modules.notifications.repository import NotificationStore
from app.core.qt.ui_theme import css_variables


def register_inbox_routes(app, *, data_dir: Path, project_root: Path, recorder, control, pet_status, character):
    store = NotificationStore(data_dir / "notifications.db")
    from app.modules.mail.router import register_mail_routes
    mail = register_mail_routes(app, data_dir, store)
    from app.modules.console.voice_jobs import VoiceJobs
    jobs = VoiceJobs(data_dir, project_root, store)
    app.state.voice_jobs = jobs

    @app.get("/static/theme.css")
    def theme():
        return Response(css_variables(), media_type="text/css")

    @app.get("/static/companion.css")
    def companion_css():
        return Response((Path(__file__).parent / "static" / "companion.css").read_text("utf-8"),
                        media_type="text/css")

    @app.get("/static/companion.js")
    def companion_js():
        return Response((Path(__file__).parent / "static" / "companion.js").read_text("utf-8"),
                        media_type="text/javascript")

    @app.get("/static/desktop-navigation.js")
    def desktop_navigation_js():
        return Response((Path(__file__).parent / "static" / "desktop-navigation.js").read_text("utf-8"),
                        media_type="text/javascript")

    @app.get("/static/companion-art.jpg")
    def companion_art():
        from fastapi.responses import FileResponse
        return FileResponse(Path(__file__).parent / "static" / "companion-art.jpg")

    @app.get("/api/inbox")
    def inbox(category: str = "all", status: str = "all", archived: bool = False,
              limit: int = 50, offset: int = 0):
        try:
            return {"ok": True, **store.list(category=category, status=status,
                                            archived=archived, limit=limit, offset=offset)}
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.get("/api/inbox/counts")
    def inbox_counts():
        return {"ok": True, "counts": store.counts()}

    @app.post("/api/inbox/bulk")
    def bulk_handle(payload: Optional[dict] = None):
        """收件箱：把待处理的消息一次处理完。

        提醒类的顺带撤掉桌宠那边的闹钟 —— 否则消息处理了，闹钟还在响。
        """
        payload = payload or {}
        action = str(payload.get("action") or "handle")
        if action != "handle":
            raise HTTPException(400, "只支持「全部处理」")
        category = str(payload.get("category") or "all")
        try:
            archived = payload.get("archived", False)
            if not isinstance(archived, bool):
                raise ValueError("归档筛选无效")
            items = store.handle_all(category=category,
                                     status=str(payload.get("status") or "all"),
                                     archived=archived)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        for item in items:
            if item.get("category") != "reminder":
                continue
            try:
                control().action("dismiss_alarm", notification_id=item["id"])
            except Exception:  # noqa: BLE001 - 桌宠没连上也要先把消息处理掉
                pass
        return {"ok": True, "handled": len(items), "counts": store.counts()}

    @app.post("/api/inbox/{nid}")
    def update(nid: str, payload: dict):
        if payload.get("action") == "snooze":
            notification = store.get(nid)
            if not notification:
                raise HTTPException(404, "通知不存在")
            if notification["category"] != "reminder":
                raise HTTPException(400, "只有提醒可以延后")
            result = control().action("reminder_snooze", text=notification["body"], notification_id=nid)
            if not result.get("ok"):
                raise HTTPException(409, result.get("error") or "桌宠未连接")
            return {"ok": True, "item": store.update(nid, "handle")}
        try:
            item = store.update(nid, str(payload.get("action") or ""))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if item is None:
            raise HTTPException(404, "通知不存在")
        if payload.get("action") == "handle" and item["category"] == "reminder":
            control().action("dismiss_alarm", notification_id=nid)
        return {"ok": True, "item": item}

    @app.get("/api/today")
    def today():
        snapshot = control().action("companion_snapshot")
        connected = bool(snapshot.get("ok"))
        from app.modules.appearance.service import resolve_avatar, avatar_revision
        if not snapshot.get("avatar"):
            from app.core.configuration.config import load_config
            try:
                cfg = load_config(project_root / "config.yaml")
                avatar = resolve_avatar(project_root, cfg.chat.bot_avatar_path)
            except Exception:
                avatar = resolve_avatar(project_root)
            snapshot["avatar"] = str(avatar) if avatar else ""
            snapshot["avatar_revision"] = avatar_revision(avatar)
        return {"ok": True, "connected": connected, "character": snapshot.get("name") or character(),
                "pet": snapshot.get("pet") if connected else pet_status(),
                "reminders": snapshot.get("reminders", []),
                "avatar": snapshot.get("avatar", ""),
                "avatar_revision": snapshot.get("avatar_revision", ""),
                "checked_in": snapshot.get("checked_in", False),
                "inbox": store.list(limit=4), "runs": recorder.list_runs(limit=4)}

    @app.get("/api/voice/jobs")
    def voice_jobs():
        return {"ok": True, "items": [jobs.public(item) for item in jobs.list()]}

    @app.get("/api/voice/profiles")
    def voice_profiles():
        return control().action("voice_profiles")

    @app.post("/api/voice/jobs/{job_id}")
    def job_action(job_id: str, payload: dict):
        try:
            item = jobs.get(job_id)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if not item:
            raise HTTPException(404, "任务不存在")
        action = payload.get("action")
        if action == "cancel" and item.get("state") == "pending":
            from app.modules.voice.job_control import request_cancel
            request_cancel(jobs.path(job_id))
            return {"ok": True, "message": "已请求取消，等待任务停止"}
        if action == "retry" and item.get("state") in {"failed", "cancelled"} and item.get("retry_args"):
            result = control().action("voice_job_retry", job_id=job_id,
                                      tool=item.get("tool"), args=item["retry_args"])
            if not result.get("ok"):
                raise HTTPException(409, result.get("error") or "重试未受理")
            return result
        raise HTTPException(409, "当前任务状态不支持此操作")

    @app.get("/api/voice/jobs/{job_id}/audio")
    def job_audio(job_id: str):
        from fastapi.responses import FileResponse
        try:
            item = jobs.get(job_id)
            path = Path((item or {}).get("path") or "").resolve()
            path.relative_to(jobs.output_dir())
        except (ValueError, OSError) as exc:
            raise HTTPException(404, "音频不可用") from exc
        if not item or item.get("state") != "done" or not path.is_file() or path.suffix.lower() not in {".wav", ".mp3", ".ogg", ".flac", ".m4a"}:
            raise HTTPException(404, "音频不可用")
        return FileResponse(path, filename=path.name)

    return mail
