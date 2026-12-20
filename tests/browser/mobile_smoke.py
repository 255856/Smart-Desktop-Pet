"""独立目录、真实 HTTP、Qt 主聊天和两个浏览器上下文。--live 只用已配置的模型和只读时间工具。"""

from http.client import HTTPConnection
from pathlib import Path
import os
import socket
import sys
import tempfile
import threading
import time
from types import SimpleNamespace

import uvicorn
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from app.core.platform.msvc_runtime import preload_system_msvc_runtime

preload_system_msvc_runtime()
from app.core.pet_control import PetControlServer
from app.modules.chat.runtime_service import ChatRuntimeService
from app.modules.console.dashboard import create_app
from app.modules.mobile.desktop import DesktopBridge
from app.modules.mobile import gateway
from app.modules.pet.feedback import StateSnapshot
from app.modules.pet.state import PetState
from app.agents.runtime.events import AgentEvent, current_run_context


def stop_entry(admin, gate):
    admin.locator('[data-mobile="stop"]').click()
    admin.locator("#mobileOff").wait_for()
    gate.thread.join(4)
    assert not gate.thread.is_alive()


def wait_for_gateway(gate):
    deadline = time.monotonic() + 3
    while not gate.server.started:
        assert time.monotonic() < deadline
        time.sleep(0.02)


def check_entry_modes(admin, gate):
    # 仅替换电脑私网检测结果。网关、控制台和浏览器均使用真实 HTTP，测试域名不出本机。
    origin = "https://pet.example.ts.net"
    info = {"origin": origin, "message": "已检测到私网转发。"}
    admin.route("**/api/mobile/network", lambda route: route.fulfill(json=info))
    host = admin.locator("#mobileHost")
    start = admin.locator('[data-mobile="start"]')
    result = admin.locator("#mobileNetwork")

    def status(hostname):
        connection = HTTPConnection("127.0.0.1", gateway.PORT, timeout=3)
        try:
            connection.request("GET", "/", headers={"Host": hostname})
            with connection.getresponse() as response:
                response.read()
                return response.status
        finally:
            connection.close()

    host.fill("")
    start.click()
    admin.locator("#mobileUrl").wait_for()
    wait_for_gateway(gate)
    codes = status("pet.example.ts.net"), status(f"localhost:{gateway.PORT}")
    assert codes == (200, 403), (gate.service.origin, codes)
    expect(admin.locator("#mobileUrl")).to_have_text(origin)
    admin.locator('[data-mobile="pair"]').click()
    expect(admin.locator("#mobileCode img")).to_be_visible()
    stop_entry(admin, gate)

    info = {"message": "尚未配置转发。"}
    host.fill("")
    start.click()
    expect(result).to_contain_text("尚未配置转发")
    assert not gate.thread.is_alive()
    info = {"message": "当前地址启用了公网 Funnel。"}
    host.fill(origin)
    start.click()
    expect(result).to_contain_text("Funnel")
    assert not gate.thread.is_alive()

    info = {"origin": origin, "message": "已检测到私网转发。"}
    host.fill("https://old.example.ts.net")
    start.click()
    expect(result).to_contain_text("不一致")
    expect(host).to_have_value("https://old.example.ts.net")
    assert not gate.thread.is_alive()
    host.fill(origin + "/")
    start.click()
    expect(admin.locator("#mobileUrl")).to_have_text(origin)
    admin.locator("#mobileOn").wait_for()
    info = {"origin": "https://new.example.ts.net", "message": "已检测到私网转发。"}
    admin.locator("#mobileCheck").click()
    expect(result).to_contain_text("不一致")
    assert gate.service.origin == origin
    stop_entry(admin, gate)
    info = {"manual": True, "message": "无法读取客户端状态。"}
    host.fill(gateway.LOCAL)
    start.click()
    expect(result).to_contain_text("HTTPS 私网地址")
    assert not gate.thread.is_alive()
    host.fill(origin)
    start.click()
    expect(result).to_contain_text("未能自动核实")
    assert gate.service.origin == origin
    stop_entry(admin, gate)
    info = {"origin": origin, "message": "已检测到私网转发。"}
    admin.get_by_role("button", name="仅本机试用").click()
    expect(admin.locator("#mobileUrl")).to_have_text(gateway.LOCAL)
    admin.locator("#mobileCheck").click()
    expect(result).to_contain_text("仅本机试用")
    assert gate.service.origin == gateway.LOCAL
    admin.unroute("**/api/mobile/network")


def exercise(root, live, chat, invoke):
    from app.core.configuration.config import load_config
    from app.ui.chat_window.message import Message

    cfg = load_config(ROOT / "config.yaml") if live else load_config()
    cfg.character.persona = "你是桌宠小汐。简短回答，只用中文。"
    cfg.character.name = "小汐"
    (root / "config.yaml").write_text("{}", encoding="utf8")
    state = PetState(level=10)
    snapshot = lambda: StateSnapshot.from_state(state)
    runtime = ChatRuntimeService(snapshot_provider=snapshot)
    runtime._trace = lambda *args: None
    calls = []
    portraits = []

    class Bridge(DesktopBridge):
        def portrait(self):
            from PIL import Image
            from io import BytesIO

            data = BytesIO()
            Image.new("RGBA", (20, 20), (len(portraits) % 256, 90, 90, 180)).save(data, "WEBP", lossless=True)
            portraits.append(time.monotonic())
            return data.getvalue()

        def agent(self, service, device, thread):
            if live:
                return super().agent(service, device, thread)
            self.service, self.device = service, device
            return self

        def run_sync_streaming(self, messages, *, context, cancel_check, on_event, plan):
            rid = context.run_id
            calls.append(rid)
            on_event(AgentEvent("text", rid, {"text": "收到"}))
            if len(calls) == 1:
                time.sleep(2)
                result = "收到，今天一起加油吧。[happiness]"
            else:
                token = current_run_context.set(context)
                try:
                    ok = self.service.confirm(self.device, "open_app", {"app_name": "计算器"})
                finally:
                    current_run_context.reset(token)
                result = "已同意" if ok else "已拒绝"
            on_event(AgentEvent("completed", rid, {"text": result, "status": "chat"}))

        def close(self):
            pass

    def desktop_message(role, text):
        def append():
            message = Message(role, text)
            chat._record_chat_message(message)
            chat.chat_store.add(role, text)
            chat._render_message(message)

        invoke(append)

    def set_busy(busy):
        chat._generating = busy
        chat._current_bot_msg = Message("assistant", "电脑正在回复") if busy else None

    def saved_turn():
        return invoke(lambda: [m.content for m in chat.chat_store.all()][-2:])

    ui = SimpleNamespace(
        cfg=cfg, state_mgr=SimpleNamespace(latest_snapshot=snapshot), state=state, _main_call=invoke,
        _ensure_chat=lambda: chat,
    )
    if live:
        from app.agents.runtime.brain_controller import BrainController
        from app.agents.tools import ToolRegistry, _time

        registry = ToolRegistry()
        _time.register(registry, state=state)
        ui.brain = SimpleNamespace(
            cfg=cfg,
            tool_registry=registry,
            root=root,
            skills_dir=root / "skills",
            memory=SimpleNamespace(system_block=lambda *_: ""),
            create_agent=lambda **kw: BrainController.create_agent(ui.brain, **kw),
        )
    # 与用户的 8767 和私网转发隔离。只覆盖这个独立测试进程的本机地址。
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        gateway.PORT = probe.getsockname()[1]
    gateway.LOCAL = f"http://localhost:{gateway.PORT}"
    gate = gateway.Gateway(root / "data", runtime, Bridge(ui))
    control = PetControlServer(
        port=0, do_action=lambda action, params: gate.manage(params) if action == "mobile" else {}
    )
    control.start()
    app = create_app(root / "data" / "traces.db", pet_control_url=control.url())
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(app, lifespan="off", log_level="error", access_log=False))
    worker = threading.Thread(target=lambda: server.run(sockets=[sock]), daemon=True)
    worker.start()
    output = ROOT / "docs" / "Develop" / "mobile-check"
    output.mkdir(exist_ok=True, parents=True)
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(channel="chromium")
            admin = browser.new_page(viewport={"width": 1280, "height": 940})
            errors = []
            admin.on("pageerror", lambda e: errors.append(str(e)))
            admin.goto("http://127.0.0.1:" + str(sock.getsockname()[1]))
            admin.set_default_timeout(9000)
            admin.locator(".tab[data-tab=config]").click()
            admin.locator("#mobileSetup summary").click()
            admin.locator("#mobileOff").wait_for()
            admin.locator("#mobileCheck").click()
            admin.wait_for_function(
                "document.querySelector('#mobileNetwork').textContent.length > 0 && !document.querySelector('#mobileCheck').disabled"
            )
            check_entry_modes(admin, gate)
            admin.locator('[data-mobile="pair"]').click()
            admin.locator("#mobileCode code").wait_for()
            expect(admin.locator("#mobileCode img")).to_be_hidden()
            key = admin.locator("#mobileCode code").text_content()
            assert key and gate.service
            phone = browser.new_context(
                viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True
            )
            page = phone.new_page()
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.set_default_timeout(11000)
            page.goto(gateway.LOCAL + ("/#pair=" + key if live else "/"))
            page.locator("#pairForm button").wait_for()
            if not live:
                assert not page.locator("#key").input_value()
                page.screenshot(path=output / "pair.png")
                page.locator("#pairSubmit").click()
                page.locator("#pairHint").get_by_text("请填写配对码").wait_for()
                page.locator("#key").fill("invalid")
                page.locator("#pairSubmit").click()
                page.locator("#pairHint").get_by_text("配对码无效").wait_for()
                page.goto(gateway.LOCAL + "/#pair=" + key)
                expect(page.locator("#key")).to_have_value(key)
                expect(page).to_have_url(gateway.LOCAL + "/")
                phone.set_offline(True)
                page.locator("#pairSubmit").click()
                page.locator("#retryPair").wait_for()
                assert not gate.service.admin()["pending"]
                phone.set_offline(False)
                page.locator("#pairHint").get_by_text("已连接电脑").wait_for()
                page.route("**/api/pair", lambda route: route.fulfill(
                    status=502, content_type="text/html", body="Bad gateway"
                ), times=1)
                page.locator("#pairSubmit").click()
                page.locator("#pairHint").get_by_text("HTTP 502").wait_for()
                assert not gate.service.admin()["pending"]
                page.locator("#retryPair").click()
                page.locator("#pairHint").get_by_text("已连接电脑").wait_for()
            page.locator("#pairForm button").click()
            page.locator("#code").wait_for()
            code = page.locator("#code").inner_text()
            assert len(code) == 6
            page.reload()
            page.locator("#code").wait_for()
            assert page.locator("#code").inner_text() == code
            admin.locator("#mobilePending input[value=sync]").check()
            if not live:
                admin.wait_for_timeout(2400)
                assert admin.locator("#mobilePending input[value=sync]").is_checked()
            admin.locator('[data-mobile="approve"]').click()
            page.locator("#home").wait_for()
            assert gate.service.admin()["devices"][0]["options"] == ["sync"]
            opt = "basic" if live else "desktop"
            admin.locator(".mobile-device input[value=" + opt + "]").check()
            admin.locator(".mobile-device input[value=mirror]").check()
            admin.locator('[data-mobile="permissions"]').click()
            admin.wait_for_timeout(550)
            assert opt in gate.service.admin()["devices"][0]["options"]
            admin.locator("#mobileSetup").screenshot(path=output / "console.png")
            # 保留手机浏览器和临时数据库，重建网关后不用再次扫码就能接续聊天。
            page.goto("about:blank")
            stop_entry(admin, gate)
            gate = gateway.Gateway(root / "data", runtime, Bridge(ui))
            admin.get_by_role("button", name="仅本机试用").click()
            admin.locator("#mobileOn").wait_for()
            wait_for_gateway(gate)
            page.goto(gateway.LOCAL)
            expect(page.locator("#online")).to_contain_text("双向同步")
            assert opt in gate.service.admin()["devices"][0]["options"]
            thread = page.locator("#messages")
            page.locator("[data-tab=account]").click()
            page.locator("#mirror").check()
            page.locator("[data-tab=chat]").click()
            expect(page.locator("#live")).to_have_js_property("naturalWidth", 20)
            page.wait_for_timeout(1300)
            page.locator("[data-tab=account]").click()
            page.locator("#mirror").uncheck()
            page.wait_for_timeout(300)
            count = len(portraits)
            assert count >= 8, count
            page.wait_for_timeout(500)
            assert len(portraits) == count and page.locator("#live").is_hidden()
            print("portrait fps (local fixture)", round((count - 1) / (portraits[-1] - portraits[0]), 1))
            page.locator("#mirror").check()
            page.locator("[data-tab=chat]").click()
            expect(page.locator("#live")).to_be_visible()
            admin.locator(".mobile-device input[value=mirror]").uncheck()
            admin.locator('[data-mobile="permissions"]').click()
            expect(page.locator("#live")).to_be_hidden()
            assert "mirror" not in gate.service.admin()["devices"][0]["options"]
            if not live:
                desktop_message("user", "电脑留言")
                thread.get_by_text("电脑留言", exact=True).wait_for()
                desktop_message("assistant", "已收到电脑留言")
                thread.get_by_text("已收到电脑留言", exact=True).wait_for()
                invoke(lambda: set_busy(True))
                thread.get_by_text("电脑正在回复", exact=True).wait_for()
            start = time.monotonic()
            question = (
                "请调用 get_current_time 查询当前时间，只告诉我小时和分钟。" if live else "今天也请多关照。"
            )
            page.locator("#draft").fill(question)
            page.locator("#send").click()
            if live:
                page.locator(".bubble.assistant").first.wait_for(timeout=30000)
                page.locator("#stop").wait_for(state="hidden", timeout=60000)
                events = list(runtime._runs.values())[-1].events
                for ev in events:
                    if ev.kind == "error":
                        import re

                        print(
                            "error",
                            re.sub(
                                r"[a-zA-Z0-9_-]{18,}|https?://\S+",
                                "…",
                                str(ev.payload.get("message", ""))[:300],
                            ),
                        )
                print(
                    "live events",
                    [
                        (e.kind, e.payload.get("tool_name"), e.payload.get("status"))
                        for e in events
                        if e.kind in ("tool", "error", "completed")
                    ],
                    "secs",
                    round(time.monotonic() - start, 2),
                )
                assert any(
                    e.kind == "tool"
                    and e.payload.get("tool_name") == "get_current_time"
                    and e.payload.get("status") == "ok"
                    for e in events
                )
                assert any(e.kind == "text" for e in events)
                saved = saved_turn()
                assert len(saved) == 2 and saved[0] == question
                assert saved[1] and saved[1] in invoke(chat.chat_view.toPlainText)
                page.reload()
                thread.get_by_text(saved[1], exact=True).wait_for()
                assert thread.locator(".bubble").count() == 2
                page.screenshot(path=output / "live.png")
            else:
                page.get_by_text("收到", exact=True).wait_for()
                phone.set_offline(True)
                page.wait_for_timeout(2700)
                phone.set_offline(False)
                page.reload()
                reply = thread.get_by_text("收到，今天一起加油吧。", exact=True)
                reply.wait_for()
                assert saved_turn() == ["电脑留言", "已收到电脑留言"]
                invoke(lambda: set_busy(False))
                limit = time.monotonic() + 5
                while saved_turn() != [question, "收到，今天一起加油吧。"]:
                    assert time.monotonic() < limit
                    time.sleep(0.05)
                desktop_message("user", question)
                thread.get_by_text(question, exact=True).nth(1).wait_for()
                assert reply.count() == 1 and thread.get_by_text(question, exact=True).count() == 2
                assert len(calls) == 1
                page.locator("#draft").fill("打开计算器")
                page.locator("#send").click()
                page.locator("#allow").wait_for()
                page.screenshot(path=output / "review.png")
                page.locator("#deny").click()
                page.locator("#messages").get_by_text("已拒绝", exact=True).wait_for()
                assert len(calls) == 2
                page.screenshot(path=output / "chat.png")
                admin.locator(".mobile-device input[value=sync]").uncheck()
                admin.locator('[data-mobile="permissions"]').click()
                thread.get_by_text("电脑留言", exact=True).wait_for(state="detached")
                assert reply.count() == 1 and thread.get_by_text(question, exact=True).count() == 1
            page.locator("[data-tab=tasks]").click()
            assert page.locator("#jobs article").count() >= 1
            admin.on("dialog", lambda d: d.accept())
            admin.locator('[data-mobile="revoke"]').click()
            page.locator("#pairForm button").wait_for()
            assert not page.locator("#messages").text_content()
            if not live:
                admin.locator('[data-mobile="pair"]').click()
                admin.locator("#mobileCode code").wait_for()
                page.locator("#key").fill(admin.locator("#mobileCode code").text_content())
                page.locator("#pairSubmit").click()
                page.locator("#code").wait_for()
                admin.locator('[data-mobile="approve"]').click()
                page.locator("#home").wait_for()
                assert gate.service.admin()["devices"][0]["options"] == []
                assert not thread.locator(".bubble").count()
                admin.locator('[data-mobile="revoke"]').click()
                page.locator("#pairForm button").wait_for()
            phone.close()
            stop_entry(admin, gate)
            admin.locator(".tab[data-tab=runs]").click()
            row = admin.locator("#runList .run-item").filter(has_text=question)
            expect(row).to_have_count(1)
            expect(row.locator(".mini-tag").first).to_have_text("手机")
            row.click()
            expect(admin.locator("#detailPanel .run-reading-title")).to_have_text(question)
            expect(admin.locator("#detailPanel .answer")).not_to_have_text("暂无回复")
            if live:
                admin.locator("#detailPanel .run-technical summary").click()
                card = admin.locator("#detailPanel .tl-card.tool").filter(has_text="查看时间").first
                expect(card).to_contain_text("已完成")
                expect(card.locator(".kv, .result-box")).to_have_count(0)
            admin.close()
            browser.close()
            assert not errors, errors
            print("browser mobile OK", "live" if live else "offline", flush=True)
    finally:
        gate.stop()
        server.should_exit = True
        worker.join(4)
        if gate.thread:
            gate.thread.join(4)
        control.stop()
        runtime.close()
        app.state.trace_recorder.close()


def run_with_qt(root, live):
    from concurrent.futures import ThreadPoolExecutor
    from app.core.configuration.config import CharacterConfig, LLMConfig
    from app.core.qt.main_thread import MainThreadInvoker
    from app.core.qt.qt_compat import QApplication
    from app.ui.chat_window import ChatWindow

    app = QApplication.instance() or QApplication([])
    invoker = MainThreadInvoker()
    chat = ChatWindow(LLMConfig(), CharacterConfig(name="测试"), asr_enabled=False)
    assert chat.chat_store.data_file.resolve().is_relative_to(root.resolve())
    assert not chat.history
    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            task = executor.submit(exercise, root, live, chat, invoker.call)
            while not task.done():
                app.processEvents()
                time.sleep(0.005)
            task.result()
    finally:
        chat.close()


if __name__ == "__main__":
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        os.environ["DESKTOP_PET_TOKEN_LEDGER"] = str(Path(tmp) / "ledger.jsonl")
        os.chdir(tmp)
        try:
            run_with_qt(Path(tmp), "--live" in sys.argv)
        finally:
            os.chdir(ROOT)
