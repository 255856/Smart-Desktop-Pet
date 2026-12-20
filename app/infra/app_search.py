"""网易云音乐客户端的窗口绑定、搜索和播放核验。界面内容只在本机比对。"""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import subprocess
import time

from app.infra.desktop_plan import Stop, UnverifiedAction, WindowMissing, bind, key, private


def _main_window(hwnd):
    import win32gui
    import pywintypes
    try:
        return win32gui.GetClassName(hwnd) == "OrpheusBrowserHost"
    except pywintypes.error:
        return False


def main_windows(*, minimized=False):
    import win32gui
    from app.infra.windows_desktop import identity
    windows = []

    def collect(hwnd, _):
        if _main_window(hwnd):
            w = identity(hwnd, allow_minimized=minimized)
            if w and w.exe.casefold() == "cloudmusic.exe":
                windows.append(w)
        return True

    win32gui.EnumWindows(collect, None)
    return windows


def current_window(window):
    from app.infra.windows_desktop import identity
    now = identity(window.hwnd)
    if not now:
        raise Stop("网易云音乐主窗口已关闭、最小化或不可用。")
    # 冷启动和切歌都会改变标题。只在此客户端的专用步骤中接受这种变化。
    if (now.exe.casefold() != "cloudmusic.exe" or not _main_window(now.hwnd)
            or replace(now, title=window.title) != window):
        raise Stop("网易云音乐的窗口或进程已更换。")
    if not now.title.isprintable() or private(now.title):
        raise Stop("网易云音乐窗口标题无法安全核对。")
    return now


def _cancel(ui):
    if ui.cancelled():
        raise Stop("已取消网易云音乐操作。")


def _launch():
    from app.core.platform.app_registry import get_registry
    path = get_registry().resolve("网易云音乐")
    if not path or not Path(path).is_absolute() or Path(path).name.casefold() != "cloudmusic.exe":
        raise Stop("没有找到网易云音乐客户端，请检查应用路径。")
    try:
        subprocess.Popen([path], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as exc:
        raise Stop("网易云音乐启动失败，请检查应用路径。") from exc
    return Path(path)


def _open_window(ui, step):
    _cancel(ui)
    windows = main_windows(minimized=True)
    path = original = None
    if windows:
        import win32gui
        original = bind([step], windows, 0)[step["window"]]
        if win32gui.IsIconic(original.hwnd):
            import ctypes
            from app.infra.windows_desktop import identity
            _cancel(ui)
            if identity(original.hwnd, allow_minimized=True) != original:
                raise Stop("待恢复的网易云音乐窗口已变化。")
            ctypes.windll.user32.ShowWindowAsync(original.hwnd, 9)  # SW_RESTORE
    else:
        _cancel(ui)
        path = _launch()
    until = time.monotonic() + (20 if path else 10)
    while time.monotonic() < until:
        _cancel(ui)
        try:
            w = bind([step], main_windows(), 0)[step["window"]]
        except WindowMissing:
            time.sleep(.2)
            continue
        if original and replace(w, title=original.title) != original:
            raise Stop("恢复时网易云音乐主窗口已更换，未搜索。")
        if path:
            import psutil
            try:
                if not path.samefile(psutil.Process(w.pid).exe()):
                    raise Stop("网易云音乐窗口与启动的客户端不一致，未搜索。")
            except (OSError, psutil.Error) as exc:
                raise Stop("无法核对网易云音乐的程序路径，未搜索。") from exc
        return w
    raise Stop("已请求打开网易云音乐，等待主窗口超时，未提交搜索。")


def run_music(ui, step, window, options):
    if not window:
        if not options.launch:
            raise WindowMissing("请先打开网易云音乐主窗口。")
        window = _open_window(ui, step)
    return search(ui, window, step["text"], play=options.play)


def search_pair(nodes):
    buttons = [n for n in nodes if n.role == "按钮" and key(n.name) in {"搜索", "search", "搜一搜"}]
    if len(buttons) != 1:
        return None
    button = buttons[0]
    box = button.element.CurrentBoundingRectangle
    height = box.bottom - box.top
    if height <= 0 or box.right <= box.left:
        return None
    # 搜索框的名称可能是动态推荐词。仅接受与搜索按钮紧邻、同一行的唯一编辑框。
    edits = []
    for node in nodes:
        if node.role != "输入框":
            continue
        rect = node.element.CurrentBoundingRectangle
        gap = max(rect.left - box.right, box.left - rect.right)
        if (rect.right - rect.left >= 2 * height and -2 <= gap <= height / 2
                and abs(rect.top - box.top) < height / 2 and abs(rect.bottom - box.bottom) < height / 2):
            edits.append(node)
    return (edits[0], button) if len(edits) == 1 else None


def _controls(ui, window):
    """只查询按钮和编辑框，不扫描歌单或读取文档。"""
    from app.infra.windows_desktop import Node
    api, tree = ui.api, ui.tree
    root = tree.ElementFromHandle(window.hwnd)
    nodes = []
    for role, kind in (("输入框", api.UIA_EditControlTypeId), ("按钮", api.UIA_ButtonControlTypeId)):
        items = root.FindAll(api.TreeScope_Descendants, tree.CreatePropertyCondition(api.UIA_ControlTypePropertyId, kind))
        if items.Length > 300:
            raise Stop("搜索控件过多，未操作")
        for i in range(items.Length):
            el = items.GetElement(i)
            if (el.CurrentProcessId == window.pid and not el.CurrentIsOffscreen
                    and not el.CurrentIsPassword and el.CurrentIsEnabled):
                nodes.append(Node(el.CurrentName or "", role, el.CurrentAutomationId or "", el))
    return search_pair(nodes)


def _value(ui, edit):
    pattern = edit.element.GetCurrentPattern(ui.api.UIA_ValuePatternId)
    if not pattern:
        raise Stop("搜索框无法回读，未提交")
    return pattern.QueryInterface(ui.api.IUIAutomationValuePattern)


def _result_visible(ui, window, query):
    # 只检查用户指定的搜索词及搜索页标志，不返回实际歌曲或其他页面内容。
    api, tree = ui.api, ui.tree
    root = tree.ElementFromHandle(window.hwnd)
    def visible(name, kind):
        items = root.FindAll(api.TreeScope_Descendants, tree.CreatePropertyCondition(api.UIA_NamePropertyId, name))
        for i in range(items.Length):
            el = items.GetElement(i)
            if (el.CurrentProcessId == window.pid and not el.CurrentIsOffscreen
                    and el.CurrentControlType == kind):
                return el.CurrentBoundingRectangle
        return None
    title = visible(query, api.UIA_TextControlTypeId)
    if not title:
        return False
    overview = visible("综合", api.UIA_TabItemControlTypeId)
    songs = visible("单曲", api.UIA_TabItemControlTypeId)
    return bool(overview and songs and title.bottom <= overview.top
                and abs(overview.top - songs.top) <= 4 and overview.right <= songs.left)


def _unique_button(ui, window, prop, value):
    api, tree = ui.api, ui.tree
    types = {api.UIA_ButtonControlTypeId}
    # 客户端的底栏播放键在暂停时也可能以菜单项暴露。不能放宽搜索区的匹配。
    if value == "btn_pc_minibar_play" and prop == api.UIA_AutomationIdPropertyId:
        types.add(api.UIA_MenuItemControlTypeId)
    root = tree.ElementFromHandle(window.hwnd)
    items = root.FindAll(api.TreeScope_Descendants, tree.CreatePropertyCondition(prop, value))
    matches = []
    for i in range(items.Length):
        el = items.GetElement(i)
        if (el.CurrentControlType in types and el.CurrentProcessId == window.pid
                and not el.CurrentIsOffscreen and el.CurrentIsEnabled and not el.CurrentIsPassword):
            matches.append(el)
    return matches[0] if len(matches) == 1 else None


def _titlebar_close(ui, window):
    """只认主窗口标题栏连续的最小化、最大化、关闭控件，排除浮层里的同名图标。"""
    api, tree = ui.api, ui.tree
    root = tree.ElementFromHandle(window.hwnd)
    rect = root.CurrentBoundingRectangle
    prev = tree.ControlViewWalker.GetPreviousSiblingElement
    items = root.FindAll(api.TreeScope_Descendants, tree.CreatePropertyCondition(api.UIA_NamePropertyId, "close"))
    matches = []
    for i in range(items.Length):
        close = items.GetElement(i)
        maximize = prev(close)
        minimize = prev(maximize) if maximize else None
        if (not minimize or minimize.CurrentName != "minimize"
                or maximize.CurrentName not in ("maximize", "restore")):
            continue
        controls = (minimize, maximize, close)
        if any(el.CurrentControlType != api.UIA_ImageControlTypeId or el.CurrentProcessId != window.pid
               or el.CurrentIsOffscreen or not el.CurrentIsEnabled or el.CurrentIsPassword for el in controls):
            continue
        a, b, c = (el.CurrentBoundingRectangle for el in controls)
        h = c.bottom - c.top
        if (h > 0 and a.right <= b.left and b.right <= c.left and c.right > c.left
                and max(abs(a.top - c.top), abs(b.top - c.top)) <= h / 2
                and 0 <= rect.right - c.right <= 4 * h and 0 <= c.top - rect.top <= 4 * h):
            matches.append(close)
    if len(matches) != 1:
        raise Stop("未识别到唯一的网易云音乐标题栏关闭按钮，未操作。")
    return matches[0]


def control_player(ui, window, action):
    """只操作已绑定的网易云主窗口。暂停不是无条件切换播放状态。"""
    from app.infra.windows_desktop import Node

    def check():
        _cancel(ui)
        current_window(window)

    check()
    if action == "close_music":
        import win32gui
        import psutil

        close = _titlebar_close(ui, window)
        pattern = close.GetCurrentPattern(ui.api.UIA_InvokePatternId)
        if not pattern or not ui.tree.CompareElements(close, _titlebar_close(ui, window)):
            raise Stop("标题栏关闭按钮不可用或已变化，未操作。")
        invoke = pattern.QueryInterface(ui.api.IUIAutomationInvokePattern)
        check()
        try:
            invoke.Invoke()
        except Exception as exc:
            raise UnverifiedAction("关窗请求中断，请检查网易云音乐窗口，未重复点击。") from exc
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            _cancel(ui)
            if (not win32gui.IsWindow(window.hwnd) or not win32gui.IsWindowVisible(window.hwnd)
                    or win32gui.IsIconic(window.hwnd)):
                if win32gui.IsWindow(window.hwnd) and win32gui.IsIconic(window.hwnd):
                    return "网易云音乐主窗口已最小化，客户端仍在运行。"
                if psutil.pid_exists(window.pid):
                    return "网易云音乐主窗口已关闭，客户端可能仍在托盘运行。"
                return "网易云音乐主窗口已关闭，原窗口进程已退出。"
            time.sleep(.1)
        raise UnverifiedAction("已请求正常关闭，主窗口仍可见。请检查是否有退出提示。")
    if action != "pause_music":
        raise Stop("未识别的播放操作。")

    def button():
        return _unique_button(ui, window, ui.api.UIA_AutomationIdPropertyId, "btn_pc_minibar_play")

    element = button()
    if element and element.CurrentName == "play":
        return "网易云音乐当前没有播放，不需要暂停。"
    if not element or element.CurrentName != "pause":
        raise Stop("未找到唯一可核实的暂停按钮，未点击。")
    role = ui.roles[element.CurrentControlType]
    node = Node("pause", role, "btn_pc_minibar_play", element)
    check()
    try:
        ui.act(window, node, {"action": "click", "target": "pause"}, check)
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            check()
            changed = button()
            if changed and changed.CurrentName == "play":
                return "网易云音乐已暂停播放。"
            time.sleep(.1)
    except Exception as exc:
        raise UnverifiedAction("暂停操作中断，请核对播放栏，未重复点击。") from exc
    raise UnverifiedAction("已点击暂停，未核实播放状态，未重复点击。")


def _playing(ui, window, query):
    # 标题可能来自上次播放，结果区也可能有同名歌曲。只认底栏的曲名和暂停按钮。
    api, tree = ui.api, ui.tree
    button = _unique_button(ui, window, api.UIA_AutomationIdPropertyId, "btn_pc_minibar_play")
    if not button or button.CurrentName != "pause":
        return False
    bar = tree.ControlViewWalker.GetParentElement(button)
    if not bar or bar.CurrentProcessId != window.pid:
        return False
    items = bar.FindAll(api.TreeScope_Children, tree.CreatePropertyCondition(api.UIA_NamePropertyId, query))
    for i in range(items.Length):
        label = items.GetElement(i)
        if (label.CurrentControlType == api.UIA_TextControlTypeId and not label.CurrentIsOffscreen
                and label.CurrentProcessId == window.pid
                and current_window(window).title.startswith(query + " - ")):
            return True
    return False


def _play_button(ui, window, query):
    from app.infra.windows_desktop import Node
    api, tree = ui.api, ui.tree
    pair = _controls(ui, window)
    if not pair or _value(ui, pair[0]).CurrentValue != query or not _result_visible(ui, window, query):
        return None
    button = _unique_button(ui, window, api.UIA_NamePropertyId, "play 播放")
    if not button:
        return None
    # 综合页单曲区按“播放按钮、首曲封面、歌名”排列。跳过不匹配的版式，
    # 不能用页标题、底栏或第二首同名歌曲证明点击第一首是正确的。
    sibling = tree.ControlViewWalker.GetNextSiblingElement
    cover = sibling(button)
    title = sibling(cover) if cover else None
    if (not title or cover.CurrentControlType != api.UIA_ImageControlTypeId
            or title.CurrentControlType != api.UIA_TextControlTypeId
            or any(el.CurrentProcessId != window.pid or el.CurrentIsOffscreen for el in (cover, title))):
        return None
    art, label = cover.CurrentBoundingRectangle, title.CurrentBoundingRectangle
    if not (button.CurrentBoundingRectangle.bottom <= label.top < art.bottom and
            label.bottom > art.top and art.right <= label.left):
        return None
    if title.CurrentName != query:
        return None
    return Node("play 播放", "按钮", button.CurrentAutomationId or "", button)


def play_result(ui, window, query, check):
    already = f"网易云音乐正在播放《{query}》，没有重新开始。"
    check()
    if _playing(ui, window, query):
        return already
    deadline = time.monotonic() + 3
    while True:
        check()
        button = _play_button(ui, window, query)
        if button:
            break
        if time.monotonic() >= deadline:
            raise Stop("无法核实单曲区第一首与歌名完全一致，未点击播放。请核对歌名。")
        time.sleep(.2)
    check()
    fresh = _play_button(ui, window, query)
    if not fresh or not ui.tree.CompareElements(button.element, fresh.element):
        raise Stop("搜索结果或播放按钮已变化，未点击播放。")
    if _playing(ui, window, query):
        return already
    check()
    try:
        ui.act(window, fresh, {"action": "click", "target": "play 播放"}, check)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            check()
            if _playing(ui, window, query):
                check()
                return f"网易云音乐正在播放《{query}》。"
            time.sleep(.2)
    except Exception as exc:
        raise UnverifiedAction("已尝试播放，核对中断，请查看播放栏，未重复点击。") from exc
    raise UnverifiedAction("已点击播放，但未核实歌名和播放状态，请查看播放栏，未重复点击。")


def _submit(ui, window, query, check):
    deadline = time.monotonic() + 7
    candidate = None
    while True:
        check()
        pair = _controls(ui, window)
        # 冷启动时搜索框可能被替换，推荐词也会改变控件名称。仅在写入前等待稳定。
        if pair and candidate and all(
            a.name == b.name and a.automation_id == b.automation_id
            and ui.tree.CompareElements(a.element, b.element)
            for a, b in zip(candidate, pair, strict=True)
        ):
            break
        candidate = pair
        if time.monotonic() >= deadline:
            raise Stop("已找到网易云音乐主窗口，搜索框尚不可用，未填写。")
        time.sleep(.2)
    edit, button = pair
    previous = _value(ui, edit).CurrentValue
    if _result_visible(ui, window, query):
        if previous != query:
            raise Stop("结果页和搜索框内容不一致，未覆盖输入。")
        check()
        return f"网易云音乐已显示「{query}」的搜索结果，未重复搜索。"
    if previous and previous != query and (private(previous) or len(previous) > 200
                                           or not _result_visible(ui, window, previous)):
        raise Stop("网易云音乐搜索框有未核实的内容，未覆盖。")
    check()
    if previous != query:
        # 提交前再次定位同一对控件，使用最新推荐词。Value 仍由 act 独立核对。
        fresh = _controls(ui, window)
        if not fresh or not all(ui.tree.CompareElements(a.element, b.element)
                                for a, b in zip(pair, fresh, strict=True)):
            raise Stop("搜索框或搜索按钮已更换，未填写。")
        edit, button = fresh
        try:
            ui.act(window, edit, {"action": "input", "target": "搜索框", "text": query}, check,
                   previous=previous)
        except UnverifiedAction as exc:
            raise UnverifiedAction("未能回读搜索词，没有点击搜索，请核对搜索框。") from exc
    try:
        check()
        refreshed = _controls(ui, window)
        if (not refreshed or not ui.tree.CompareElements(edit.element, refreshed[0].element)
                or not ui.tree.CompareElements(button.element, refreshed[1].element)
                or _value(ui, refreshed[0]).CurrentValue != query):
            raise Stop("控件或搜索词已变化")
        check()
    except Exception as exc:
        raise UnverifiedAction("已填写搜索词，未能再次核对搜索框和按钮，未点击。") from exc
    try:
        ui.act(window, refreshed[1], {"action": "click", "target": "搜索"}, check)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            check()
            if _result_visible(ui, window, query) and _value(ui, edit).CurrentValue == query:
                check()
                return f"已在网易云音乐打开「{query}」的搜索结果。"
            time.sleep(.25)
    except Exception as exc:
        raise UnverifiedAction("已尝试搜索，无法核对网易云音乐的结果页，请查看窗口，勿重复提交。") from exc
    raise UnverifiedAction("已填写并点击网易云音乐搜索，未核实结果页，未播放。请查看窗口，勿重复提交。")


def search(ui, window, query, *, play=False):
    def check(**kwargs):
        _cancel(ui)
        current_window(window)

    receipt = _submit(ui, window, query, check)
    if not play:
        return receipt + "本次未播放歌曲。"
    try:
        return play_result(ui, window, query, check)
    except UnverifiedAction as exc:
        raise UnverifiedAction(receipt + str(exc)) from exc
    except Stop as exc:
        return {"not_played": receipt + str(exc)}
    except Exception:
        return {"not_played": receipt + "无法识别单曲区，未点击播放。"}
