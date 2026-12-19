"""危险工具确认弹窗 (_confirm_dangerous_tool) 单元测试。"""
import time
import pytest

def wait_for(app, condition):
    deadline = time.monotonic() + 3
    while not condition() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(.005)
    assert condition()


from app.ui.chat_window import _DANGEROUS_LABELS


class TestDangerousLabels:
    def test_all_keys_translated(self):
        for k in ("open_app", "open_website", "lock_screen", "kill_process",
                  "run_script", "set_wifi", "set_bluetooth", "shutdown_computer"):
            assert k in _DANGEROUS_LABELS
            assert _DANGEROUS_LABELS[k]    # 非空

    def test_label_is_chinese(self):
        # 应是中文标签，不是 raw name
        assert _DANGEROUS_LABELS["lock_screen"] == "锁屏"
        assert _DANGEROUS_LABELS["kill_process"] == "杀进程"
        assert _DANGEROUS_LABELS["set_wifi"] == "开关 Wi-Fi"


class TestConfirmDangerousTool:
    """验证 _confirm_dangerous_tool 的集成点（不真弹窗，避免 offscreen 卡死）。"""

    def test_dangerous_tool_set_passed_to_agent(self):
        """真正需要确认的工具必须都在 DANGEROUS_TOOLS 里。"""
        from app.agents.tools._risk import DANGEROUS_TOOLS
        for k in _DANGEROUS_LABELS:
            if k in ("open_app", "open_website"):
                continue  # 已有意移出，见下方回归测试
            assert k in DANGEROUS_TOOLS, (
                f"危险工具 {k!r} 应在 DANGEROUS_TOOLS 里")

    def test_open_actions_are_not_dangerous(self):
        """回归：open_app / open_website 不得再要求确认。

        这两个是桌宠最高频、零破坏性的操作，列为危险工具会导致每次都要过弹窗。
        """
        from app.agents.tools._risk import DANGEROUS_TOOLS
        assert "open_app" not in DANGEROUS_TOOLS
        assert "open_website" not in DANGEROUS_TOOLS
        # 真正有破坏性的必须仍在
        for k in ("lock_screen", "kill_process", "run_script", "shutdown_computer"):
            assert k in DANGEROUS_TOOLS, f"{k} 不该被移出危险工具表"





def test_confirmation_runs_on_qt_thread_and_requires_actual_answer(qapp, monkeypatch, tmp_path):
    import threading
    from app.ui.chat_window import ChatWindow
    from app.core.configuration.config import CharacterConfig, LLMConfig
    from app.core.qt.qt_compat import QThread
    window = ChatWindow(LLMConfig(api_key="fake"), CharacterConfig(), cwd=str(tmp_path))
    seen, answer = [], []
    def dialog(name, args, done):
        seen.append((QThread.currentThread() == window.thread(), name))
        done(False)
    monkeypatch.setattr(window, "_show_confirm_box", dialog)
    worker = threading.Thread(target=lambda: answer.append(window._confirm_dangerous_tool("medium_tool", "{}")))
    worker.start()
    wait_for(qapp, lambda: bool(answer))
    worker.join(1)
    assert seen == [(True,"medium_tool")]
    assert answer == [False]
    window.deleteLater()


def test_cancelled_confirmation_does_not_approve_or_leave_pending(qapp, monkeypatch, tmp_path):
    import threading
    from app.ui.chat_window import ChatWindow
    from app.core.configuration.config import CharacterConfig, LLMConfig
    window = ChatWindow(LLMConfig(api_key="fake"), CharacterConfig(), cwd=str(tmp_path))
    cancel, shown, answer = threading.Event(), [], []
    monkeypatch.setattr(window, "_show_confirm_box", lambda *args: shown.append(True))
    worker = threading.Thread(target=lambda: answer.append(window._confirm_dangerous_tool(
        "send_email", "{}", cancel_check=cancel.is_set)))
    worker.start()
    wait_for(qapp, lambda: bool(shown))
    assert window._confirm_dangerous_tool("send_email", "{}") is None
    cancel.set()
    wait_for(qapp, lambda: bool(answer))
    worker.join(1)
    assert answer == [None]
    assert not window._confirm_in_progress
    qapp.processEvents()
    window.deleteLater()


def test_desktop_confirmation_shows_frozen_windows_and_plain_steps(qapp):
    from app.infra.desktop_plan import DesktopPlan, Window, current_plan
    from app.ui.chat_window.confirm_dialog import _DangerConfirmDialog, confirmation_text
    from app.core.qt.qt_compat import QPlainTextEdit

    scope = {"当前窗口": Window(1, 25, "演示程序", "demo.exe", 1)}
    token = current_plan.set(DesktopPlan((), scope))
    try:
        text = confirmation_text("desktop_control", {"steps": [
            {"window": "当前窗口", "action": "input", "target": "备注", "text": "<b>你好</b>"}]})
    finally:
        current_plan.reset(token)
    dialog = _DangerConfirmDialog("desktop_control", text)
    body = dialog.findChild(QPlainTextEdit)
    assert body.isReadOnly() and body.toPlainText() == text
    assert all(value in text for value in ("演示程序", "demo.exe", "<b>你好</b>", "备注", "Esc", "聊天模型", "12 步"))
    assert "进程 25" not in text
    assert dialog._no_btn.isDefault() and not dialog._yes_btn.isDefault()
    dialog.reject()


def test_desktop_progress_is_visible_and_cleared_after_the_turn(qapp, tmp_path):
    from app.ui.chat_window import ChatWindow
    from app.core.configuration.config import CharacterConfig, LLMConfig
    window = ChatWindow(LLMConfig(api_key="fake"), CharacterConfig(), cwd=str(tmp_path))
    window._on_meta("meta", {"event": "desktop_progress", "text": "正在识别目标窗口"})
    assert window.input_status.text() == "正在识别目标窗口"
    assert window._desktop_progress_active
    window._release_turn_state()
    assert not window._desktop_progress_active
    assert window.input_status.text() != "正在识别目标窗口"
    window.deleteLater()


def test_email_confirmation_preserves_plain_text_and_shows_actual_address(qapp):
    from app.ui.chat_window.confirm_dialog import _DangerConfirmDialog, confirmation_text
    from app.core.qt.qt_compat import QPlainTextEdit
    args = dict(sender="me@example.org", recipient="friend@example.org", subject="会议",
                reply_id="message-1", body="<h1>保持纯文本</h1>" + "正文" * 1200)
    text = confirmation_text("send_email", args)
    dialog = _DangerConfirmDialog("send_email", text)
    body = dialog.findChild(QPlainTextEdit)
    assert body.isReadOnly() and body.toPlainText() == text
    assert all(x in text for x in args.values())
    assert dialog._no_btn.isDefault() and not dialog._yes_btn.isDefault()
    dialog.reject()
    how = confirmation_text("click_mouse", {"count": 3})
    assert all(word in how for word in ["3 次", "500 毫秒", "Esc", "F8", "15 秒"])


def test_desktop_confirmation_explains_bounded_task_and_returns_task_choice(qapp):
    from app.infra.desktop_plan import DesktopPlan, DesktopTaskPrompt, Window, current_plan, DesktopTaskChoice
    from app.ui.chat_window.confirm_dialog import _DangerConfirmDialog, confirmation_text
    scope = {"练习": Window(1, 25, "练习", "demo.exe", 1)}
    scope["记事本"] = Window(2, 26, "无标题 - Notepad", "Notepad.exe", 2)
    token = current_plan.set(DesktopPlan((), scope, task_goal="算出结果并填写备注"))
    try:
        step = dict(window="练习", action="click", target="开始")
        text = confirmation_text("desktop_control", {"steps": [step]})
        dialog = _DangerConfirmDialog("desktop_control", text)
        assert dialog._yes_btn.text() == "允许本次任务"
        assert all(fragment in text for fragment in ("算出结果并填写备注", "练习", "60 秒", "12 步"))
        dialog._yes_btn.click()
        assert isinstance(dialog.choice, DesktopTaskChoice)

        manual = dict(window="记事本", action="input", target="用户选定", text="仅本地测试")
        manual_text = confirmation_text("desktop_control", {"steps": [manual]})
        assert type(manual_text) is str and not isinstance(manual_text, DesktopTaskPrompt)
    finally:
        current_plan.reset(token)


@pytest.mark.parametrize("action", ["task", "click_mouse", "deny", "close", "vision"])
def test_modal_confirmation_keeps_explicit_choice_after_close(qapp, monkeypatch, tmp_path, action):
    """必须经过真实 exec() 和跨线程回调，直接调用按钮槽无法复现关闭后丢失确认。"""
    import threading
    from types import SimpleNamespace
    from app.ui.chat_window import ChatWindow, confirm_dialog
    from app.core.qt.qt_compat import QTimer
    from app.core.configuration.config import CharacterConfig, LLMConfig
    from app.infra.desktop_plan import DesktopPlan, DesktopTaskChoice, VisionChoice, Window, current_plan

    window = ChatWindow(LLMConfig(api_key="fake"), CharacterConfig(), cwd=str(tmp_path))
    target = Window(1, 22, "计算器", "CalculatorApp.exe", 1)
    step = dict(window="计算器", action="observe")
    if action == "vision":
        step.update(action="vision", target="历史")
    plan = DesktopPlan((), {"计算器": target}, vision=SimpleNamespace(local=True, url="本机", model="模拟"))
    answers = []
    real_exec = confirm_dialog._DangerConfirmDialog.exec

    def run_dialog(dialog):
        finish = {"deny": dialog._no_btn.click, "close": window._close_confirm_box}
        QTimer.singleShot(0, finish.get(action, dialog._yes_btn.click))
        return real_exec(dialog)

    monkeypatch.setattr(confirm_dialog._DangerConfirmDialog, "exec", run_dialog)

    def ask():
        token = current_plan.set(plan)
        try:
            if action == "click_mouse":
                answers.append(window._confirm_dangerous_tool("click_mouse", {"count": 1}))
            else:
                answers.append(window._confirm_dangerous_tool("desktop_control", {"steps": [step]}))
        finally:
            current_plan.reset(token)

    worker = threading.Thread(target=ask)
    worker.start()
    wait_for(qapp, lambda: bool(answers))
    worker.join(1)
    assert len(answers) == 1
    if action == "task":
        assert isinstance(answers[0], DesktopTaskChoice)
    elif action == "vision":
        assert isinstance(answers[0], VisionChoice)
    else:
        assert answers[0] is (action in {"once", "click_mouse"})
    assert not window._confirm_in_progress and window._confirm_box is None
    window.deleteLater()


def test_desktop_copy_choice_crosses_qt_thread_without_real_clipboard(qapp, monkeypatch, tmp_path):
    import threading
    from types import SimpleNamespace
    from app.ui.chat_window import ChatWindow, confirm_dialog
    from app.core.qt.qt_compat import QTimer
    from app.core.configuration.config import CharacterConfig, LLMConfig
    from app.infra.desktop_message import MessageChoice, prepare_review
    from app.infra.desktop_plan import DesktopPlan, Window, current_plan

    window = ChatWindow(LLMConfig(api_key="fake"), CharacterConfig(), cwd=str(tmp_path))
    target = Window(1, 22, "微信", "Weixin.exe", 1)
    step = dict(window="微信", action="draft", target="文件传输助手", text="原文", send=True)
    review, adapter = prepare_review(target, step)
    plan = DesktopPlan((), {"微信": target}, review=review, adapter=adapter)
    answers, copied = [], []
    clipboard = SimpleNamespace(setText=copied.append, text=lambda: copied[-1])
    monkeypatch.setattr(confirm_dialog, "QApplication", SimpleNamespace(clipboard=lambda: clipboard))
    real_exec = confirm_dialog.MessageDialog.exec

    def run_dialog(dialog):
        assert not hasattr(dialog, "send_btn")
        dialog.editor.setPlainText("本机编辑\n第二行")
        QTimer.singleShot(0, dialog.copy_btn.click)
        return real_exec(dialog)

    monkeypatch.setattr(confirm_dialog.MessageDialog, "exec", run_dialog)

    def ask():
        token = current_plan.set(plan)
        try:
            answers.append(window._confirm_dangerous_tool("desktop_control", {"steps": [step]}))
        finally:
            current_plan.reset(token)

    worker = threading.Thread(target=ask)
    worker.start()
    wait_for(qapp, lambda: bool(answers))
    worker.join(1)
    assert answers == [MessageChoice("copy", "本机编辑\n第二行")]
    assert copied == ["本机编辑\n第二行"]
    assert not window._confirm_in_progress and window._confirm_box is None
    window.deleteLater()
