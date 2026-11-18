"""页面拆分后，HTML 引用的每个资源仍通过真实路由可用。"""
import re

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.modules.console import dashboard
from app.modules.console.assets import STATIC, register_asset_routes


def test_dashboard_asset_links_are_served_and_private_paths_are_rejected():
    app = FastAPI()
    register_asset_routes(app)
    with TestClient(app) as client:
        for asset in re.findall(r'(?:href|src)="(/static/[^\"]+)"', dashboard._HTML_PAGE):
            if asset == "/static/mail.js":
                # 邮件资源由自己的 router 注册，其接口覆盖放在邮件套件。
                continue
            response = client.get(asset)
            assert response.status_code == 200, asset
            content_type = response.headers["content-type"]
            assert ("css" if asset.endswith(".css") else "javascript") in content_type
            assert response.headers["cache-control"] == "no-cache"
        for asset in ("/static/dashboard.html", "/static/%2e%2e/config.yaml", "/static/pages/missing.js"):
            assert client.get(asset).status_code == 404
    # 配置仍由服务端注入 HTML，外部脚本不再含无法替换的模板占位符。
    assert 'data-mem-max-nodes="__MEM_MAX_NODES__"' in dashboard._HTML_PAGE
    assert "__MEM_MAX_NODES__" not in (STATIC / "pages/memory-network.js").read_text("utf-8")
