"""用已配置的模型操作两个专用 Win32 窗口。仅在 Windows 显式开启真实模型测试时运行。"""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest


def _practice_window(title, label, journal):
    import win32con as c
    import win32gui as gui

    def handle(hwnd, message, wparam, lparam):
        if message == c.WM_COMMAND and wparam == 101:
            with journal.open("a", encoding="utf-8") as log:
                log.write(title + "\n")
            gui.SetWindowText(status, "测试完成")
            return 0
        return gui.DefWindowProc(hwnd, message, wparam, lparam)

    wc = gui.WNDCLASS()
    wc.lpszClassName = "PetClickTest"
    wc.hInstance = gui.GetModuleHandle(None)
    wc.lpfnWndProc = handle
    cls = gui.RegisterClass(wc)
    # 放在底层，不抢走用户正在使用的窗口焦点。点击走控件本身的 Invoke。
    hwnd = gui.CreateWindowEx(c.WS_EX_TOOLWINDOW | c.WS_EX_NOACTIVATE, cls, title,
                              c.WS_OVERLAPPEDWINDOW, 20, 20, 300, 180, 0, 0, wc.hInstance, None)
    flags = c.WS_CHILD | c.WS_VISIBLE
    gui.CreateWindow("BUTTON", label, flags, 20, 12, 180, 38, hwnd, 101, wc.hInstance, None)
    status = gui.CreateWindow("STATIC", "准备就绪", flags, 20, 70, 180, 32, hwnd, 102, wc.hInstance, None)
    gui.SetWindowPos(hwnd, c.HWND_BOTTOM, 20, 20, 300, 180, c.SWP_NOACTIVATE | c.SWP_SHOWWINDOW)
    print(hwnd, flush=True)
    gui.PumpMessages()


@pytest.mark.real_model
@pytest.mark.skipif(sys.platform != "win32" or os.getenv("SKIP_E2E") == "1", reason="需要 Windows 实机联调")
def test_model_observes_and_clicks_only_practice_windows(tmp_path, monkeypatch, qapp):
    from app.agents.runtime.langchain_agent import LangChainAgent, LangChainAgentConfig
    from app.agents.tools import ToolRegistry, _desktop
    from app.core.configuration.config import CharacterConfig, LLMConfig, load_config
    from app.core.qt.qt_compat import QTimer
    from app.infra import windows_desktop as desktop
    from app.infra.desktop_plan import PlanError, bind
    from app.ui.chat_window import ChatWindow, confirm_dialog

    llm = load_config().llm
    if not llm.api_key:
        pytest.skip("未配置模型 API")
    journal = tmp_path / "clicks.txt"
    buttons = {"桌宠练习甲": "蓝色测试", "桌宠练习乙": "橙色测试"}
    windows, processes, events = [], [], []
    registry = ToolRegistry()
    _desktop.register(registry)
    registry.seal_baseline()
    agent = LangChainAgent(llm, registry, "你是桌宠。", cwd=str(tmp_path), memory_store=object(),
                           thread_id="desktop-practice", cfg=LangChainAgentConfig(enable_checkpointer=False))
    chat = ChatWindow(LLMConfig(), CharacterConfig(), cwd=str(tmp_path))
    try:
        for title, label in buttons.items():
            proc = subprocess.Popen([sys.executable, __file__, title, label, str(journal)],
                                    creationflags=subprocess.CREATE_NO_WINDOW, stdout=subprocess.PIPE)
            processes.append(proc)
            target = desktop.identity(int(proc.stdout.readline()))
            assert target and target.pid == proc.pid and target.title == title
            windows.append(target)

        def only_practice(steps):
            # 在窗口枚举前隔离，只允许本次创建的两个进程，禁止截屏、输入和切前台。
            scope = bind(steps, windows, 0)
            for step in steps:
                action, w = step["action"], scope[step["window"]]
                if (action not in {"observe", "click", "wait"} or step.get("ocr")
                        or desktop.identity(w.hwnd) != w
                        or (action == "click" and step["target"] not in (buttons[w.title], "#101"))):
                    raise PlanError("超出练习窗口的测试范围。")
            return scope

        monkeypatch.setattr(desktop, "prepare", only_practice)
        modal = confirm_dialog._DangerConfirmDialog.exec

        def accept_practice(dialog):
            assert dialog._name == "desktop_control"
            QTimer.singleShot(0, dialog._yes_btn.click)
            return modal(dialog)

        monkeypatch.setattr(confirm_dialog._DangerConfirmDialog, "exec", accept_practice)
        agent.on_confirm_needed(lambda cid, name, args: chat._confirm_dangerous_tool(name, args))
        goal = ("先观察桌宠练习甲和桌宠练习乙两个窗口，找到各自名称带颜色的测试按钮。"
                "然后按甲、乙的顺序各点一次，每次都核对该窗口新出现的“测试完成”。")
        with ThreadPoolExecutor(max_workers=1) as pool:
            task = pool.submit(agent.run_sync_streaming, [{"role": "user", "content": goal}],
                               timeout=75, on_event=events.append)
            while not task.done():
                qapp.processEvents()
                time.sleep(.01)
            task.result()
        assert journal.is_file() and journal.read_text(encoding="utf-8").splitlines() == list(buttons)
        results = [e.payload["content"] for e in events if e.kind == "tool" and e.payload["status"] == "ok"]
        assert all(any(label in result for result in results) for label in buttons.values())
        assert sum(result.count("已核对预期结果") for result in results) == 2
        assert events[-1].payload["status"] == "success"
    finally:
        for proc in processes:
            if proc.poll() is None:
                proc.terminate()
            proc.wait(timeout=5)
            proc.stdout.close()
        agent.close()
        chat.deleteLater()


if __name__ == "__main__":
    _practice_window(sys.argv[1], sys.argv[2], Path(sys.argv[3]))
