"""一次确认仅允许在独立 Edge 或 Chrome 访客窗口提交指定的必应搜索。"""
from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess
import time
from urllib.parse import parse_qs, urlsplit, urlencode

from app.infra.desktop_plan import Stop, UnverifiedAction


def _guest(title):
    return title.replace("Microsoft\u200b Edge", "Microsoft Edge").endswith(tuple(
        f" - {name} - Microsoft Edge" for name in ("访客", "[访客]", "Guest", "[Guest]")))


def _bing(address, query=None):
    if not isinstance(address, str) or not address.isprintable():
        return False
    try:
        url = urlsplit(address)
        if url.scheme != "https" or url.netloc not in {"www.bing.com", "cn.bing.com", "bing.com"}:
            return False
        if query is None:
            return url.path in ("", "/")
        return url.path == "/search" and parse_qs(url.query, keep_blank_values=True).get("q") == [query]
    except ValueError:
        return False


def _launch(browser="Edge", url="https://www.bing.com/"):
    import win32gui as gui

    chrome = browser == "Chrome"
    binary = "Google/Chrome/Application/chrome.exe" if chrome else "Microsoft/Edge/Application/msedge.exe"
    for folder in ("ProgramFiles(x86)", "ProgramFiles"):
        if os.environ.get(folder):
            exe = Path(os.environ[folder]) / binary
            if exe.is_file():
                break
    else:
        raise Stop(f"未找到系统安装的 {browser}，未搜索")
    # 独立配置目录使访客窗口不复用用户日常浏览器进程。只记录启动前的句柄，不读取页面标题。
    profile = Path(os.environ["LOCALAPPDATA"]) / "DesktopPet" / (browser + "Search")
    before = set()
    gui.EnumWindows(lambda h, _: before.add(h) or True, None)
    subprocess.Popen([str(exe), "--guest", "--disable-sync", "--no-first-run", "--no-default-browser-check",
                      f"--user-data-dir={profile}", "--new-window", url],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def created():
        import psutil
        import win32process
        from app.infra.windows_desktop import identity
        found = []

        def collect(h, _):
            if h in before or not gui.IsWindowVisible(h) or gui.GetClassName(h) != "Chrome_WidgetWin_1":
                return True
            try:
                proc = psutil.Process(win32process.GetWindowThreadProcessId(h)[1])
                if (Path(proc.exe()) == exe and
                        {"--guest", "--disable-sync", f"--user-data-dir={profile}"} <= set(proc.cmdline())):
                    w = identity(h)
                    if w and w.pid == proc.pid and (chrome or _guest(w.title)):
                        found.append(w)
            except psutil.Error:
                pass
            return True

        gui.EnumWindows(collect, None)
        if len(found) > 1:
            raise Stop(f"同时出现多个 {browser} 访客窗口，无法确定搜索目标")
        return found[0] if found else None

    return created


def _element(ui, window, aid, *, address=False):
    # 搜索页面上的任何同名文本都不构成地址证明。只采用浏览器原生地址栏。
    api, tree = ui.api, ui.tree
    root = tree.ElementFromHandle(window.hwnd)
    prop = api.UIA_ClassNamePropertyId if address else api.UIA_AutomationIdPropertyId
    items = root.FindAll(api.TreeScope_Descendants, tree.CreatePropertyCondition(prop, aid))
    visible = []
    for index in range(items.Length):
        el = items.GetElement(index)
        if address:
            # Edge 的工具栏搜索框也叫 OmniboxViewViews，甚至具有相同 ID。
            bar = tree.ControlViewWalker.GetParentElement(el)
            if not bar or bar.CurrentClassName != "LocationBarView":
                continue
            toolbar = tree.ControlViewWalker.GetParentElement(bar)
            toolbar_name = "ToolbarView" if window.exe.lower() == "chrome.exe" else "EdgeToolbarView"
            if not toolbar or toolbar.CurrentClassName != toolbar_name:
                continue
        if (el.CurrentProcessId == window.pid and el.CurrentIsEnabled and not el.CurrentIsOffscreen
                and not el.CurrentIsPassword):
            visible.append(el)
    if len(visible) > 1:
        raise Stop("搜索页面存在多个同名控件，无法核实目标")
    return visible[0] if visible else None


def _value(ui, el):
    if el is None or el.CurrentControlType != ui.api.UIA_EditControlTypeId:
        return None
    pattern = el.GetCurrentPattern(ui.api.UIA_ValuePatternId)
    return pattern.QueryInterface(ui.api.IUIAutomationValuePattern) if pattern else None


def _address(ui, w):
    el = _element(ui, w, "OmniboxViewViews", address=True)
    if el is None or not (el.CurrentAutomationId or "").startswith("view_"):
        return ""
    value = _value(ui, el)
    return value.CurrentValue if value else ""


def _guest_label(label):
    # Chrome 同时打开多个访客窗口时会在原生头像按钮上显示计数。
    return bool(re.fullmatch(r"(?:访客|Guest)(?: \([1-9]\d{0,2}\))?", label or ""))


def _chrome_guest(ui, window):
    api, tree = ui.api, ui.tree
    root = tree.ElementFromHandle(window.hwnd)
    avatars = root.FindAll(api.TreeScope_Descendants,
                           tree.CreatePropertyCondition(api.UIA_ClassNamePropertyId, "AvatarToolbarButton"))
    if avatars.Length != 1:
        return False
    avatar = avatars.GetElement(0)
    toolbar = tree.ControlViewWalker.GetParentElement(avatar)
    return bool(toolbar and toolbar.CurrentClassName == "ToolbarView" and avatar.CurrentProcessId == window.pid
                and not avatar.CurrentIsOffscreen and _guest_label(avatar.CurrentName))


def _chrome_address(address, query):
    # Chrome 的原生地址栏可能省略 https://，只验证可见域名、路径和完整搜索词。
    if not address or address.startswith(("/", "\\")):
        return False
    return _bing(address if "://" in address else "https://" + address, query)


def search(query, ui, *, browser="Edge"):
    from app.infra.windows_desktop import identity

    deadline = time.monotonic() + 22

    def check():
        if ui.cancelled() or time.monotonic() >= deadline:
            raise Stop("已取消或等待必应搜索页超时")

    def wait_for(read):
        while True:
            check()
            value = read()
            if value:
                return value
            time.sleep(.12)

    check()
    if browser == "Chrome":
        # 此版本的 Chrome 不向 UIA 暴露网页表单。由启动参数提交一次，之后只读原生工具栏。
        created = _launch("Chrome", "https://www.bing.com/search?" + urlencode({"q": query}))

        def chrome_result():
            w = created()
            return (w and _chrome_guest(ui, w) and _chrome_address(_address(ui, w), query)
                    and ui.same_window(w))
        try:
            wait_for(chrome_result)
        except Exception as exc:
            raise UnverifiedAction("已请求 Chrome 搜索，未核实访客窗口的地址或搜索词，请查看窗口，勿重复提交。") from exc
        return "已在 Chrome 访客窗口核对必应搜索地址和搜索词，未检查结果正文。"
    if browser != "Edge":
        raise Stop("未指定受支持的浏览器")
    created = _launch()

    def search_button(w):
        # 输入后首页可能隐藏 search_icon，改为显示表单的提交按钮。
        for aid in ("sb_form_go", "search_icon"):
            button = _element(ui, w, aid)
            if button is None or (aid == "sb_form_go" and button.CurrentControlType != ui.api.UIA_ButtonControlTypeId):
                continue
            pattern = button.GetCurrentPattern(ui.api.UIA_InvokePatternId)
            if pattern:
                return pattern.QueryInterface(ui.api.IUIAutomationInvokePattern)

    def ready():
        w = created()
        # 首次加载时搜索框会先出现，按钮稍后才支持 Invoke。
        if (w and _bing(_address(ui, w)) and _value(ui, _element(ui, w, "sb_form_q"))
                and search_button(w)):
            return w

    window = wait_for(ready)

    def verify():
        check()
        if not ui.same_window(window) or not _bing(_address(ui, window)):
            raise Stop("搜索窗口或地址已变化，未提交")

    verify()
    edit = _value(ui, _element(ui, window, "sb_form_q"))
    if not edit or edit.CurrentIsReadOnly or edit.CurrentValue != "":
        raise Stop("未找到可核实的空白必应搜索框")
    verify()

    def filled():
        verify()
        invoke = search_button(window)
        edit = _value(ui, _element(ui, window, "sb_form_q"))
        if edit and edit.CurrentValue == query:
            return invoke
        if edit and edit.CurrentValue:
            raise Stop("搜索词已变化")

    try:
        edit.SetValue(query)
        invoke = wait_for(filled)
        verify()
    except Exception as exc:
        raise UnverifiedAction("未核实搜索框内容或按钮，未点击搜索") from exc

    def submitted():
        # 导航后标题必然改变。此时仅核对同一进程、句柄和地址，不再执行写入或点击。
        current = identity(window.hwnd)
        if (not current or not _guest(current.title)
                or (current.pid, current.started) != (window.pid, window.started)):
            raise Stop("搜索窗口已变化")
        return _bing(_address(ui, window), query)

    try:
        invoke.Invoke()
        wait_for(submitted)
    except Exception as exc:
        raise UnverifiedAction("已尝试搜索，未核实结果页的地址和搜索词，请查看 Edge，勿重复提交") from exc
    return "已在 Edge 访客窗口填写并点击必应搜索，已核对结果页地址和搜索词。"
