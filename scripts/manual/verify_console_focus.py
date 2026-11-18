"""在系统 Chrome 里验证控制台的键盘可达与焦点可见。

只测「能不能只用键盘操作 + 焦点看得见」，不碰业务数据。
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import socket
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

# 8766 是控制台的默认端口，可能被桌面端占着；换一个端口起服务，
# 而且端口先 bind 再交给 uvicorn —— 占用时会直接报错，不会静默换端口。
PORT = 8799


def verify(output: Path) -> dict:
    import uvicorn
    from playwright.sync_api import sync_playwright
    from app.modules.console import dashboard

    output.mkdir(parents=True, exist_ok=True)
    checks = []
    probe = {}
    # 自己建临时目录：sqlite 的 WAL 文件让 TemporaryDirectory 的清理偶尔报错，
    # 清理失败不该把已经跑完的验收判成失败。
    temp = tempfile.mkdtemp(prefix="pet-console-focus-")
    try:
        root = Path(temp)
        app = dashboard.create_app(root / "traces.db")
        listener = socket.socket()
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", PORT))
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", lifespan="off"))
        worker = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        worker.start()
        deadline = time.monotonic() + 20
        while not server.started and time.monotonic() < deadline:
            time.sleep(.05)
        assert server.started, "控制台未启动"
        try:
            with sync_playwright() as pw:
                browser = pw.chromium.launch(channel="chrome", headless=True)
                context = browser.new_context(viewport={"width": 1440, "height": 1000})
                page = context.new_page()
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto("http://127.0.0.1:%d/#runs" % PORT, wait_until="networkidle")
                page.wait_for_selector("#filters .chip")

                chips = page.locator("#filters .chip")
                tags = chips.evaluate_all("els => els.map(e => e.tagName)")
                probe["chip_tags"] = tags
                assert all(tag == "BUTTON" for tag in tags), "筛选 chip 不是按钮：%s" % tags

                search_aria = page.locator("#search").get_attribute("aria-label")
                probe["search_aria_label"] = search_aria
                assert search_aria, "搜索框没有 aria-label"

                # 只用键盘：Tab 走到第一个筛选 chip，Enter 切换
                page.locator("#search").focus()
                page.keyboard.press("Tab")
                focused = page.evaluate("() => document.activeElement.textContent.trim()")
                probe["tab_from_search"] = focused
                assert focused == "全部", "Tab 没停在第一个筛选 chip：%s" % focused

                failed = page.locator('#filters .chip[data-f="failed"]')
                failed.focus()
                page.keyboard.press("Enter")
                page.wait_for_timeout(300)
                pressed = chips.evaluate_all(
                    "els => els.map(e => [e.dataset.f, e.getAttribute('aria-pressed'), e.classList.contains('active')])")
                probe["chips_after_enter"] = pressed
                selected = [row for row in pressed if row[2]]
                assert len(selected) == 1 and selected[0][0] == "failed", \
                    "Enter 之后选中态不对：%s" % pressed
                assert selected[0][1] == "true", "aria-pressed 没跟上：%s" % pressed

                # 焦点环：跟主题走的强调色，且真的画出来了
                ring = failed.evaluate("el => getComputedStyle(el).boxShadow")
                probe["focus_ring_shadow"] = ring
                assert "rgb" in ring and "0px 0px 0px" in ring, "焦点环没画出来：%s" % ring

                page.locator("#filters").screenshot(path=str(output / "filters-light.png"))
                page.evaluate('setThemeMode("dark")')
                page.wait_for_function('document.documentElement.dataset.theme==="dark"')
                page.wait_for_timeout(600)   # 等 chip 的 .15s 过渡跑完再取色/截图
                page.locator("#filters").screenshot(path=str(output / "filters-dark.png"))
                dark_ring = failed.evaluate("el => getComputedStyle(el).boxShadow")
                probe["focus_ring_shadow_dark"] = dark_ring
                assert dark_ring != ring, "深色主题下焦点环没跟着换色"
                checks.append("筛选 chip 是真按钮，Tab 可达，Enter 可切换，aria-pressed 与选中态一致")
                checks.append("焦点环在浅深两个主题下都跟着主题色走")

                # 收件箱按钮的 aria-label 要带未读数
                inbox_aria = page.locator("#headerInboxBtn").get_attribute("aria-label")
                probe["inbox_aria_label"] = inbox_aria
                assert inbox_aria and "收件箱" in inbox_aria, "收件箱按钮缺 aria-label：%s" % inbox_aria

                probe["page_errors"] = errors
                assert not errors, errors
                browser.close()
        finally:
            server.should_exit = True
            worker.join(timeout=10)
            listener.close()
    finally:
        shutil.rmtree(temp, ignore_errors=True)
    probe["checks"] = checks
    probe["port"] = PORT
    return probe


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "tests/_artifacts/console_focus")
    args = parser.parse_args()
    result = verify(args.output.resolve())
    (args.output.resolve() / "probe.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), "utf-8")
    print(json.dumps(result, ensure_ascii=False))
