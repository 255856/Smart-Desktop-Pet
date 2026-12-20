"""Windows UI Automation 与本地窗口 OCR。只有执行进程加载 COM 和图像模块。"""
from __future__ import annotations

import ctypes
from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from app.core.platform.desktop_apps import BROWSERS, app_name
from app.infra.desktop_plan import (MUSIC_ACTIONS, PICK_EDITOR, Window, Stop, UnverifiedAction, Replan, WindowMissing,
                                    bind, key, private, run_steps, unsafe, validate)


def identity(hwnd, *, allow_minimized=False):
    import psutil
    import win32gui as gui
    import win32process
    import pywintypes

    try:
        if not (gui.IsWindowVisible(hwnd) and gui.IsWindowEnabled(hwnd)) or (
                not allow_minimized and gui.IsIconic(hwnd)):
            return None
        cls = gui.GetClassName(hwnd)
        if cls in {"Shell_TrayWnd", "Progman", "WorkerW", "#32770", "ConsoleWindowClass"}:
            return None
        pid = win32process.GetWindowThreadProcessId(hwnd)[1]
        title = gui.GetWindowText(hwnd)
        if pid == os.getpid() or not title or len(title) > 250:
            return None
        process = psutil.Process(pid)
        exe, started = process.name(), process.create_time()
        if cls == "ApplicationFrameWindow" and exe.casefold() == "applicationframehost.exe":
            # 部分 Windows 计算器的按键由独立进程提供。只认唯一、可见的直属内容窗口，
            # 不将外框下任意第三方进程的控件加入可操作范围。
            core = "Windows.UI.Core.CoreWindow"
            child = gui.FindWindowEx(hwnd, 0, core, None)
            if (child and gui.IsWindowVisible(child) and gui.IsWindowEnabled(child)
                    and not gui.FindWindowEx(hwnd, child, core, None)):
                content_pid = win32process.GetWindowThreadProcessId(child)[1]
                content = psutil.Process(content_pid)
                content_exe = content.name()
                if content_exe.casefold() == "calculatorapp.exe":
                    return Window(hwnd, content_pid, title, content_exe, content.create_time(),
                                  content_hwnd=child, host_pid=pid, host_started=started)
        return Window(hwnd, pid, title, exe, started)
    except (psutil.Error, pywintypes.error, OSError):
        return None


def calculator_is_open():
    """只核对系统计算器的中英文窗口，不取按键、算式或其他应用的标题。"""
    if sys.platform != "win32":
        return False
    import win32gui as gui
    for title in ("计算器", "Calculator"):
        hwnd = gui.FindWindow(None, title)
        if hwnd and (w := identity(hwnd)) and w.exe.casefold() == "calculatorapp.exe":
            return True
    return False


def prepare(steps):
    if sys.platform != "win32":
        raise Stop("桌面操作仅支持 Windows。")
    import win32gui as gui
    import win32process
    validate(steps)
    if steps[0]["action"] == "search" and app_name(steps[0]["window"]) in BROWSERS:
        # 仅在确认后创建专用访客窗口，不枚举或绑定用户正在浏览的页面。
        return {}
    if steps[0]["action"] == "search" or steps[0]["action"] in MUSIC_ACTIONS:
        from app.infra.app_search import main_windows
        return bind(steps, main_windows(), 0)
    foreground = gui.GetForegroundWindow()
    windows = []

    def collect(hwnd, _):
        w = identity(hwnd)
        if w:
            windows.append(w)
        return True

    deadline = time.monotonic() + 1.8
    while True:
        windows.clear()
        gui.EnumWindows(collect, None)
        # 从桌宠聊天框发起时，选用它下面第一个普通窗口。仅已知应用可等待启动。
        if foreground and win32process.GetWindowThreadProcessId(foreground)[1] == os.getpid():
            foreground = next((w.hwnd for w in windows if not gui.GetWindowLong(w.hwnd, -20) & 0x80), 0)
        try:
            return bind(steps, windows, foreground)
        except WindowMissing:
            if time.monotonic() >= deadline or not all(app_name(s["window"]) for s in steps):
                raise
            time.sleep(.2)


@dataclass
class Node:
    name: str
    role: str
    automation_id: str = ""
    element: object = None
    point: tuple | None = None
    focused: bool = False
    area: str = ""

    def matches(self, label, action):
        if action == "input" and self.role != "输入框":
            return False
        if action == "click" and self.role not in ("按钮", "选项卡", "复选框", "菜单项", "文字定位"):
            return False
        if label.startswith("#"):
            return bool(self.automation_id) and self.automation_id == label[1:]
        return key(label) == key(self.name)

    def summary(self):
        desc = {"类型": self.role, "名称": self.name[:70]}
        if self.area:
            desc["区域线索"] = self.area
        if self.automation_id and not private(self.automation_id):
            desc["ID"] = "#" + self.automation_id[:60]
        if self.role == "输入框":
            desc["焦点"] = self.focused
        return desc


class WindowsDesktop:
    def __init__(self):
        import comtypes.client as client
        self.api = u = client.GetModule("UIAutomationCore.dll")
        self.tree = client.CreateObject(u.CUIAutomation, interface=u.IUIAutomation)
        # 批量读取常用属性。实际操作前仍直接查询控件，避免用旧快照点击。
        self.cache = self.tree.CreateCacheRequest()
        for prop in ("ControlType", "IsOffscreen", "IsEnabled", "IsPassword", "Name", "AutomationId",
                     "HasKeyboardFocus", "IsValuePatternAvailable", "ValueIsReadOnly", "ProcessId"):
            self.cache.AddProperty(getattr(u, "UIA_" + prop + "PropertyId"))
        self.roles = {
            u.UIA_ButtonControlTypeId: "按钮", u.UIA_EditControlTypeId: "输入框",
            u.UIA_DocumentControlTypeId: "输入框",
            u.UIA_MenuItemControlTypeId: "菜单项", u.UIA_CheckBoxControlTypeId: "复选框",
            u.UIA_TabItemControlTypeId: "选项卡", u.UIA_TextControlTypeId: "文字",
        }

    def cancelled(self):
        return bool(ctypes.windll.user32.GetAsyncKeyState(0x1B) & 0x8000)

    def same_window(self, w):
        return identity(w.hwnd) == w

    def foreground(self, w):
        import win32gui as gui
        return gui.GetForegroundWindow() == w.hwnd

    def focus(self, w):
        import win32gui as gui
        if not self.foreground(w):
            try:
                gui.SetForegroundWindow(w.hwnd)
            except Exception:
                pass  # Windows 可能拒绝抢前台，调用方仍会等待并检查用户手动切换的结果。

    def scan(self, w, ocr):
        if not self.same_window(w):
            raise Stop("窗口已变化")
        if ocr:
            return scan_ocr(w)
        root = self.tree.ElementFromHandle(w.content_hwnd or w.hwnd)
        items = root.FindAllBuildCache(self.api.TreeScope_Descendants, self.tree.CreateTrueCondition(), self.cache)
        if items.Length > 1600:
            raise Stop("界面控件过多，请缩小目标范围或指定文字识别")
        nodes = []
        for i in range(items.Length):
            el = items.GetElement(i)
            role = self.roles.get(el.CachedControlType)
            if not role or el.CachedIsOffscreen or not el.CachedIsEnabled or el.CachedIsPassword:
                continue
            name, aid = el.CachedName or "", el.CachedAutomationId or ""
            if private(name) or private(aid) or el.CachedProcessId != w.pid:
                continue
            if role == "输入框":
                # 不缓存正文。只有支持写入和回读的文档/编辑框才作为候选。
                if not el.GetCachedPropertyValue(self.api.UIA_IsValuePatternAvailablePropertyId):
                    continue
                if el.GetCachedPropertyValue(self.api.UIA_ValueIsReadOnlyPropertyId):
                    continue
                nodes.append(Node(name, role, aid, el, focused=bool(el.CachedHasKeyboardFocus)))
            elif name or aid:
                nodes.append(Node(name, role, aid, el))
        return nodes

    def wait_for_pick(self, check):
        from ctypes.wintypes import MSG
        ui, message = ctypes.windll.user32, MSG()
        if not ui.RegisterHotKey(None, 4, 0x4000, 0x77):
            raise Stop("F8 已被占用，未填写")
        try:
            until = time.monotonic() + 15
            while time.monotonic() < until:
                check()
                if ui.PeekMessageW(ctypes.byref(message), None, 0x312, 0x312, 1) and message.wParam == 4:
                    return
                time.sleep(.04)
            raise Stop("未在 15 秒内按 F8 选定输入区")
        finally:
            ui.UnregisterHotKey(None, 4)

    def pick_editor(self, w, check):
        self.wait_for_pick(check)
        return self.selected_editor(w)

    def pick_notepad(self, *, launch):
        import win32api
        import win32gui

        def check():
            if self.cancelled():
                raise Stop("已取消，未填写")

        check()
        if launch:
            try:
                subprocess.Popen([str(Path(win32api.GetSystemDirectory()) / "notepad.exe")],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except OSError as exc:
                raise Stop("系统记事本启动失败，请手动打开空白文档") from exc
        self.wait_for_pick(check)
        return identity(win32gui.GetForegroundWindow())

    def selected_editor(self, w, *, document_only=False):
        if not self.foreground(w):
            raise Stop("选定窗口不在前台")
        focused = self.tree.GetFocusedElement()
        matches = [n for n in self.scan(w, False) if n.role == "输入框" and n.focused
                   and self.tree.CompareElements(focused, n.element)]
        if len(matches) != 1:
            raise Stop("选定区域无法核实为可回读的输入框，请使用草稿")
        if document_only and focused.CurrentControlType != self.api.UIA_DocumentControlTypeId:
            raise Stop("请选定记事本正文区，未填写其他输入框")
        return matches[0]

    def act(self, w, node, step, check, *, previous=""):
        if node.point:
            return click_ocr(w, node, check)
        el, u = node.element, self.api
        if ((el.CurrentName or "") != node.name or (el.CurrentAutomationId or "") != node.automation_id
                or self.roles.get(el.CurrentControlType) != node.role or el.CurrentIsOffscreen
                or not el.CurrentIsEnabled or el.CurrentIsPassword or el.CurrentProcessId != w.pid):
            raise Stop("控件身份或可用状态已改变")
        kind = {"输入框": "Value", "选项卡": "SelectionItem", "复选框": "Toggle"}.get(node.role, "Invoke")
        pattern = el.GetCurrentPattern(getattr(u, "UIA_" + kind + "PatternId"))
        if not pattern:
            raise Stop("应用未提供这个控件的操作接口")
        p = pattern.QueryInterface(getattr(u, "IUIAutomation" + kind + "Pattern"))
        if kind == "Value":
            def verify_focus():
                if step["target"] == PICK_EDITOR and (
                        not self.foreground(w) or not el.CurrentHasKeyboardFocus
                        or not self.tree.CompareElements(el, self.tree.GetFocusedElement())):
                    raise Stop("选定输入区已失去焦点")
            verify_focus()
            if previous and (w.exe.casefold() != "cloudmusic.exe" or step["target"] != "搜索框"):
                raise Stop("不能覆盖普通输入框。")
            if p.CurrentIsReadOnly or p.CurrentValue != previous:
                raise Stop("只填写可写的空白输入框")
            check()
            verify_focus()
            if p.CurrentValue != previous:
                raise Stop("输入内容已变化，未填写。")
            try:
                p.SetValue(step["text"])
                # Chromium 内嵌编辑框异步应用更改。只等原值消失，不重写。
                deadline = time.monotonic() + 1
                while p.CurrentValue == previous and time.monotonic() < deadline:
                    check(after_input=True)
                    verify_focus()
                    time.sleep(.05)
                check(after_input=True)
                verify_focus()
                if p.CurrentValue != step["text"]:
                    raise UnverifiedAction("输入后核对不一致")
            except Exception as exc:
                raise UnverifiedAction("无法核实填写结果，请检查草稿") from exc
        else:
            check()
            getattr(p, "Select" if kind == "SelectionItem" else kind)()


def client_pixels(hwnd, flags=3):
    """只让指定窗口绘制客户区，不截取桌面或覆盖在其上的其他程序。"""
    import win32gui as gui
    _, _, width, height = gui.GetClientRect(hwnd)
    if min(width, height) < 10 or max(width, height) > 4096 or width * height > 9000000:
        raise Stop("目标窗口尺寸超出本地识别范围")
    dc = gui.GetDC(hwnd)
    dst = gui.CreateCompatibleDC(dc)
    bmp = None
    try:
        bmp = gui.CreateCompatibleBitmap(dc, width, height)
        gui.SelectObject(dst, bmp)
        if not ctypes.windll.user32.PrintWindow(ctypes.c_void_p(hwnd), ctypes.c_void_p(dst), flags):
            raise Stop("目标窗口不支持读取画面")
        pixels = ctypes.create_string_buffer(width * height * 4)
        size = ctypes.windll.gdi32.GetBitmapBits(ctypes.c_void_p(int(bmp)), len(pixels), pixels)
        if size != len(pixels):
            raise Stop("目标窗口的画面格式不支持识别")
        return width, height, pixels.raw
    finally:
        gui.DeleteDC(dst)
        gui.ReleaseDC(hwnd, dc)
        if bmp:
            gui.DeleteObject(bmp)


def scan_ocr(w):
    # 透明窗口的合成帧有时是空白的。第二次让应用直接重画客户区，始终不读屏幕缓冲区。
    for flags in (3, 1):
        if identity(w.hwnd) != w:
            raise Stop("窗口已变化")
        nodes = recognize_pixels(*client_pixels(w.hwnd, flags))
        if nodes:
            return nodes
    return []


def recognize_pixels(width, height, pixels):
    import asyncio
    from winsdk.windows.graphics.imaging import SoftwareBitmap, BitmapPixelFormat, BitmapAlphaMode
    from winsdk.windows.media.ocr import OcrEngine
    from winsdk.windows.storage.streams import DataWriter

    engine = OcrEngine.try_create_from_user_profile_languages()
    if not engine:
        raise Stop("本机没有可用的 Windows 文字识别语言")
    # 系统识别器容易漏掉小字号中文。放大后再映射回客户区物理像素。
    scale = 2 if max(width, height) <= 1600 and width * height <= 1600000 else 1
    if scale == 2:
        from PIL import Image
        image = Image.frombytes("RGBA", (width, height), pixels, "raw", "BGRA")
        width, height = width * scale, height * scale
        pixels = image.convert("RGB").resize((width, height), Image.Resampling.LANCZOS).tobytes("raw", "BGRX")
    with DataWriter() as writer:
        writer.write_bytes(pixels)
        bitmap = SoftwareBitmap.create_copy_from_buffer(writer.detach_buffer(), BitmapPixelFormat.BGRA8,
                                                         width, height, BitmapAlphaMode.IGNORE)

    async def recognize():
        return await engine.recognize_async(bitmap)

    with bitmap:
        lines = asyncio.run(recognize()).lines
    nodes = []
    for line in lines:
        words = list(line.words)
        if not words or private(line.text):
            continue
        a, b = words[0].bounding_rect, words[-1].bounding_rect
        pos = (int((a.x + b.x + b.width) / (2 * scale)), int((a.y + a.height / 2) / scale))
        # 仅作相对位置线索，不能用分区推断真实会话身份或输入能力。
        x, y = pos[0] * scale / width, pos[1] * scale / height
        area = "左侧" if x < .32 else "右上" if y < .12 else "右下" if y > .72 else "右中"
        nodes.append(Node(line.text, "文字定位", point=pos, area=area))
    return nodes


def click_ocr(w, node, check):
    import win32gui as gui
    import win32process

    def check_foreground():
        if gui.GetForegroundWindow() != w.hwnd:
            raise Stop("目标窗口不在前台，未点击。请先将它切到最前面")

    # 自绘界面的整行文字需连续两次位置一致，且命中点确实属于已确认的前台窗口。
    check_foreground()
    matches = [n for n in scan_ocr(w) if key(n.name) == key(node.name)]
    if len(matches) != 1 or matches[0].point != node.point:
        raise Stop("画面文字或位置已变化")
    pt = gui.ClientToScreen(w.hwnd, node.point)
    child = gui.WindowFromPoint(pt)
    if (not child or gui.GetAncestor(child, 2) != w.hwnd
            or win32process.GetWindowThreadProcessId(child)[1] != w.pid):
        raise Stop("文字位置被遮挡或不在目标窗口，未点击")
    if unsafe(gui.GetWindowText(child)) or gui.GetClassName(child).lower() in {"edit", "combobox"}:
        raise Stop("命中敏感控件或编辑区，不能按画面文字点击")
    x, y = gui.ScreenToClient(child, pt)
    if not (0 <= x < 32768 and 0 <= y < 32768):
        raise Stop("控件位置无效")
    check()
    check_foreground()
    if gui.WindowFromPoint(pt) != child or gui.ClientToScreen(w.hwnd, node.point) != pt:
        raise Stop("目标发生移动")
    from app.infra.windows_click import WindowsClick
    send = WindowsClick().ui.SendMessageTimeoutW
    packed = x | (y << 16)
    down = send(child, 0x201, 1, packed, 0x23, 200, None)
    up = send(child, 0x202, 0, packed, 0x23, 200, None)
    if not down or not up:
        raise UnverifiedAction("目标窗口未响应点击")


def _local_landmark(w, target, width, height, pixels):
    """优先用同名的原生控件复核。只把唯一匹配项的类型和相对区域带出识别进程。"""
    import win32gui
    from app.infra.desktop_plan import region_of
    try:
        matches = [n for n in WindowsDesktop().scan(w, False) if n.matches(target, "wait")]
        if len(matches) == 1:
            node = matches[0]
            rect = node.element.CurrentBoundingRectangle
            point = win32gui.ScreenToClient(w.hwnd, ((rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2))
            return {"来源": "控件", "类型": node.role, "区域": region_of(point, width, height)}
        if not matches and not target.startswith("#"):
            matches = [n for n in recognize_pixels(width, height, pixels) if key(n.name) == key(target)]
            if len(matches) == 1:
                return {"来源": "OCR", "类型": "文字", "区域": region_of(matches[0].point, width, height)}
    except Exception:
        pass  # 无本地旁证时保留只读识图，不赋予操作权限。
    return None


def vision_frame(w, target=None):
    import base64
    import io
    from PIL import Image
    if identity(w.hwnd) != w:
        raise Stop("窗口已变化，未读取画面")
    width, height, pixels = client_pixels(w.hwnd)
    if identity(w.hwnd) != w:
        raise Stop("窗口已变化，已丢弃画面")
    image = Image.frombytes("RGB", (width, height), pixels, "raw", "BGRX")
    image.thumbnail((1280, 1280))
    output = io.BytesIO()
    image.save(output, format="PNG")
    frame = "data:image/png;base64," + base64.b64encode(output.getvalue()).decode("ascii")
    if target is None:
        return frame
    local = _local_landmark(w, target, width, height, pixels)
    if identity(w.hwnd) != w:
        raise Stop("复核期间窗口发生变化，已丢弃画面")
    return {"frame": frame, "local": local}


def execute(steps, scope, cancelled, *, music=None):
    # 隔离可能卡死的第三方 UIA 提供方。请求超时或 Esc 后不遗留可继续操作的工作线程。
    payload = json.dumps([steps, {k: asdict(v) for k, v in scope.items()}, asdict(music) if music else None]).encode()
    ui = ctypes.windll.user32
    if not ui.RegisterHotKey(None, 3, 0x4000, 0x1B):
        raise Stop("无法注册 Esc 停止键，未开始操作")
    try:
        with subprocess.Popen([sys.executable, "-m", "app.infra.windows_desktop"],
                              creationflags=subprocess.CREATE_NO_WINDOW, cwd=Path(__file__).resolve().parents[2],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as worker:
            # 冷启动可能消耗 20 秒，仍需为搜索和播放核对留出时间。
            deadline = time.monotonic() + (44 if music and music.launch and not scope else 28)
            try:
                from ctypes.wintypes import MSG
                message = MSG()
                while True:
                    if (cancelled() or ui.GetAsyncKeyState(0x1B) & 0x8000
                            or ui.PeekMessageW(ctypes.byref(message), None, 0x312, 0x312, 1)):
                        raise UnverifiedAction("已取消。当前步骤可能已执行，请核对界面，勿自动重试")
                    if time.monotonic() > deadline:
                        raise UnverifiedAction("执行超时，操作结果未确认，请核对界面")
                    try:
                        raw, _ = worker.communicate(payload, timeout=.04)
                        break
                    except subprocess.TimeoutExpired:
                        payload = None
            finally:
                if worker.poll() is None:
                    worker.kill()
                    worker.communicate()
            if worker.returncode or not raw:
                raise UnverifiedAction("桌面识别进程异常，操作结果未确认")
            result = json.loads(raw)
            if "replan" in result:
                raise Replan(result["replan"])
            if "unknown" in result:
                raise UnverifiedAction(result["unknown"])
            if "error" in result:
                raise Stop(result["error"])
            return result["results"]
    finally:
        ui.UnregisterHotKey(None, 3)


if __name__ == "__main__":
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(-4)
        plan, bindings, music = json.load(sys.stdin)
        frozen = {k: Window(**v) for k, v in bindings.items()}
        validate(plan)
        if plan[0]["action"] in MUSIC_ACTIONS:
            from app.infra.app_search import control_player
            step = plan[0]
            response = {"results": [control_player(WindowsDesktop(), frozen[step["window"]], step["action"])]}
        elif plan[0]["action"] == "search":
            step = plan[0]
            app = app_name(step["window"])
            if app in BROWSERS:
                from app.infra.edge_search import search
                result = search(step["text"], WindowsDesktop(), browser=app)
            else:
                from app.infra.app_search import run_music
                from app.infra.desktop_plan import MusicOptions
                result = run_music(WindowsDesktop(), step, frozen.get(step["window"]), MusicOptions(**(music or {})))
            response = {"results": [result]}
        elif plan[0]["action"] == "vision":
            response = {"results": [vision_frame(frozen[plan[0]["window"]], plan[0]["target"])]}
        else:
            response = {"results": run_steps(plan, frozen, WindowsDesktop())}
    except Replan as exc:
        response = {"replan": exc.observation}
    except UnverifiedAction as exc:
        response = {"unknown": str(exc)}
    except Stop as exc:
        response = {"error": str(exc)}
    except Exception as exc:
        response = {"unknown": f"桌面接口不可用或控件已变化（{type(exc).__name__}），已停止，请核对界面"}
    print(json.dumps(response))
