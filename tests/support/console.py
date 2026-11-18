"""旧源码护栏读取页面实际引用的资源，避免绑定脚本必须内联的布局。"""
import re
from pathlib import Path

STATIC = Path(__file__).resolve().parents[2] / "app/modules/console/static"


def console_source(fetch=None) -> str:
    def read(name):
        if fetch is not None:
            response = fetch("/static/" + name)
            response.raise_for_status()
            return response.text
        return (STATIC / name).read_text("utf-8")

    if fetch is None:
        html = (STATIC / "dashboard.html").read_text("utf-8")
    else:
        response = fetch("/")
        response.raise_for_status()
        html = response.text
    html = re.sub(
        r'<link rel="stylesheet" href="/static/([^\"]+)">',
        lambda m: ("<style>" + read(m[1]) + "</style>")
        if fetch is not None or (STATIC / m[1]).is_file() else m[0],
        html,
    )
    return re.sub(
        r'<script src="/static/([^\"]+)"></script>',
        lambda m: "<script>" + read(m[1]) + "</script>",
        html,
    )
