"""头像预览与上传接口，不依赖桌面 Qt。"""
from pathlib import Path

from fastapi import HTTPException, Request
from fastapi.responses import FileResponse
from starlette.concurrency import run_in_threadpool

from app.modules.appearance.service import MAX_AVATAR_BYTES, avatar_allowed, resolve_avatar, save_avatar


def register_avatar_routes(app, root: Path, control):
    @app.get("/api/avatar")
    def preview(path: str = "", v: str = ""):
        source = Path(path)
        target = (source if source.is_absolute() else root / source).resolve()
        # 默认头像可以来自图标/精灵；只开放解析器选中的这一张，不能任意读素材。
        if not avatar_allowed(root, target) and target != resolve_avatar(root):
            raise HTTPException(400, "请选择头像目录中的图片")
        if not target.is_file():
            raise HTTPException(404, "头像文件不存在")
        return FileResponse(target, headers={"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff"})

    @app.post("/api/avatar")
    async def upload(request: Request):
        data = bytearray()
        async for chunk in request.stream():
            data.extend(chunk)
            if len(data) > MAX_AVATAR_BYTES:
                raise HTTPException(413, "头像不能超过 5 MB")
        try:
            target = await run_in_threadpool(save_avatar, root, bytes(data))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        result = await run_in_threadpool(control().action, "set_avatar", path=str(target))
        if not result.get("ok"):
            raise HTTPException(409, result.get("error") or "头像已保存，桌宠连接恢复后可在头像列表中选用")
        return {"ok": True, "path": str(target)}
