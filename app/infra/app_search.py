"""已绑定应用内的搜索。只接受原生可回读的空白编辑框和唯一搜索按钮。"""
from __future__ import annotations

import time

from app.infra.desktop_plan import Stop, UnverifiedAction, key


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


def search(ui, window, query):
    if window.exe.casefold() != "cloudmusic.exe":
        raise Stop("应用与搜索目标不一致，未执行")

    def check(**kwargs):
        if ui.cancelled() or not ui.same_window(window):
            raise Stop("已取消或窗口已变化")

    deadline = time.monotonic() + 4
    while True:
        check()
        pair = _controls(ui, window)
        if pair:
            break
        if time.monotonic() >= deadline:
            raise Stop("没有找到相邻的唯一搜索框和按钮，未填写。请打开网易云主窗口或手动搜索。")
        time.sleep(.2)
    edit, button = pair
    if _result_visible(ui, window, query):
        raise Stop("搜索结果标志已存在，未重复提交")
    check()
    try:
        ui.act(window, edit, {"action": "input", "target": "搜索框", "text": query}, check)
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
                return "已在网易云音乐核对搜索词和新出现的搜索结果页，未播放。"
            time.sleep(.25)
    except Exception as exc:
        raise UnverifiedAction("已尝试搜索，无法核对网易云音乐的结果页，请查看窗口，勿重复提交。") from exc
    raise UnverifiedAction("已填写并点击网易云音乐搜索，未核实结果页，未播放。请查看窗口，勿重复提交。")
