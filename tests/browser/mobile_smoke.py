"""独立目录、真实 HTTP、两个浏览器上下文。--live 只用已配置的模型和只读时间工具。"""

from pathlib import Path
import os
import socket
import sys
import tempfile
import threading
import time
from types import SimpleNamespace

import uvicorn
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from app.core.platform.msvc_runtime import preload_system_msvc_runtime

preload_system_msvc_runtime()
from app.core.pet_control import PetControlServer
from app.modules.chat.runtime_service import ChatRuntimeService
from app.modules.console.dashboard import create_app
from app.modules.mobile.desktop import DesktopBridge
from app.modules.mobile.gateway import Gateway, LOCAL
from app.modules.pet.feedback import StateSnapshot
from app.modules.pet.state import PetState
from app.agents.runtime.events import AgentEvent, current_run_context


def exercise(root, live):
    from app.core.configuration.config import load_config

    cfg = load_config(ROOT / "config.yaml") if live else load_config()
    cfg.character.persona = "你是桌宠小汐。简短回答，只用中文。"
    cfg.character.name = "小汐"
    (root / "config.yaml").write_text("{}", encoding="utf8")
    state = PetState(level=10)
    snapshot = lambda: StateSnapshot.from_state(state)
    runtime = ChatRuntimeService(snapshot_provider=snapshot)
    runtime._trace = lambda *args: None
    calls = []

    class Bridge(DesktopBridge):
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

    ui = SimpleNamespace(
        cfg=cfg, state_mgr=SimpleNamespace(latest_snapshot=snapshot), state=state, _main_call=lambda f: f()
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
    gate = Gateway(root / "data", runtime, Bridge(ui))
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
            admin.locator("#mobileCheck").click()
            admin.wait_for_function(
                "document.querySelector('#mobileNetwork').textContent.length > 0 && !document.querySelector('#mobileCheck').disabled"
            )
            admin.locator("#mobileHost").fill("")
            admin.locator('[data-mobile="start"]').click()
            admin.locator('[data-mobile="pair"]').click()
            admin.locator("#mobileCode code").wait_for()
            key = admin.locator("#mobileCode code").text_content()
            assert key and gate.service
            phone = browser.new_context(
                viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True
            )
            page = phone.new_page()
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.set_default_timeout(11000)
            page.goto(LOCAL + "/#pair=" + key)
            page.locator("#pairForm button").wait_for()
            if not live:
                page.locator("#key").fill("")
                page.screenshot(path=output / "pair.png")
                page.locator("#key").fill(key)
            page.locator("#pairForm button").click()
            page.locator("#code").wait_for()
            assert len(page.locator("#code").inner_text()) == 6
            admin.locator('[data-mobile="approve"]').click()
            page.locator("#home").wait_for()
            opt = "basic" if live else "desktop"
            admin.locator(".mobile-device input[value=" + opt + "]").check()
            admin.locator('[data-mobile="permissions"]').click()
            admin.wait_for_timeout(550)
            assert opt in gate.service.admin()["devices"][0]["options"]
            admin.locator("#mobileSetup").screenshot(path=output / "console.png")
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
                page.screenshot(path=output / "live.png")
            else:
                page.get_by_text("收到", exact=True).wait_for()
                phone.set_offline(True)
                page.wait_for_timeout(2700)
                phone.set_offline(False)
                page.reload()
                page.get_by_text("收到，今天一起加油吧。", exact=True).first.wait_for(state="attached")
                assert len(calls) == 1
                page.locator("#draft").fill("打开计算器")
                page.locator("#send").click()
                page.locator("#allow").wait_for()
                page.screenshot(path=output / "review.png")
                page.locator("#deny").click()
                page.locator("#messages").get_by_text("已拒绝", exact=True).wait_for()
                assert len(calls) == 2
                page.screenshot(path=output / "chat.png")
            page.locator("[data-tab=tasks]").click()
            assert page.locator("#jobs article").count() >= 1
            admin.on("dialog", lambda d: d.accept())
            admin.locator('[data-mobile="revoke"]').click()
            page.locator("#pairForm button").wait_for()
            assert not page.locator("#messages").text_content()
            admin.locator('[data-mobile="stop"]').click()
            admin.locator("#mobileOff").wait_for()
            assert not errors, errors
            print("browser mobile OK", "live" if live else "offline", flush=True)
            browser.close()
    finally:
        gate.stop()
        server.should_exit = True
        worker.join(4)
        if gate.thread:
            gate.thread.join(4)
        control.stop()
        runtime.close()
        app.state.trace_recorder.close()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        os.environ["DESKTOP_PET_TOKEN_LEDGER"] = str(Path(tmp) / "ledger.jsonl")
        os.chdir(tmp)
        try:
            exercise(Path(tmp), "--live" in sys.argv)
        finally:
            os.chdir(ROOT)
