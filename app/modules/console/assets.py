"""控制台静态资源入口；仅公开随应用提供的文件。"""
from pathlib import Path

from fastapi import HTTPException
from fastapi.responses import FileResponse, Response

from app.core.qt.ui_theme import css_variables

STATIC = Path(__file__).parent / "static"
ASSETS = frozenset({
    "dashboard.css", "companion.css", "common.js", "dashboard.js",
    "companion.js", "desktop-navigation.js", "companion-art.jpg",
    "pages/runs.js", "pages/cost.js", "pages/memory.js", "pages/memory-network.js",
    "pages/decision.js", "pages/tools.js", "pages/settings.js",
    "pages/diagnostics.js", "pages/companion-views.js", "pages/mobile.js",
})


def register_asset_routes(app):
    @app.get("/static/theme.css")
    def theme():
        return Response(css_variables(), media_type="text/css", headers={"Cache-Control": "no-cache"})

    @app.get("/static/{asset:path}")
    def static_asset(asset: str):
        if asset not in ASSETS:
            raise HTTPException(404, "资源不存在")
        return FileResponse(STATIC / asset, headers={"Cache-Control": "no-cache"})
