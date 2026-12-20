"""限定窗口的桌面操作。确认前冻结窗口身份，确认后只在绑定的窗口内重新识别。"""
from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass, replace
import re
import time
import threading
import unicodedata
from app.core.platform.desktop_apps import BROWSERS, PROCESSES, SEARCH_APPS, app_name

current_plan = ContextVar("confirmed_desktop_plan", default=None)
PICK_EDITOR = "用户选定"
ACTIONS = {"observe": "识别界面", "click": "点击", "input": "填写空白输入框", "wait": "等待出现", "focus": "切到前台"}
ACTIONS["draft"] = "核对消息草稿"
ACTIONS["vision"] = "视觉识别界面结构"
ACTIONS["search"] = "在指定应用搜索"
MUSIC_ACTIONS = {"pause_music": "暂停网易云音乐", "close_music": "关闭网易云音乐主窗口"}
ACTIONS.update(MUSIC_ACTIONS)
_TEXT = {"type": "string", "minLength": 1, "maxLength": 100}
SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["steps"],
    "properties": {"steps": {"type": "array", "minItems": 1, "maxItems": 12,
        "description": "按顺序执行。每步指定已打开的窗口，跨应用直接更换 window。",
        "items": {"type": "object", "additionalProperties": False, "required": ["window", "action"],
            "properties": {
                "window": {**_TEXT, "description": "唯一的标题片段、程序名或「当前窗口」"},
                "action": {"type": "string", "enum": list(ACTIONS)},
                "target": {**_TEXT, "description": "click/input/wait 必填，控件准确名称，或 #自动化ID。普通 input 还可单步用「用户选定」等待手动聚焦并按 F8"},
                "text": {"type": "string", "minLength": 1, "maxLength": 2000, "description": "input 单行最多 300 字，draft 为完整正文，search 为用户原文中的搜索词"},
                "send": {"type": "boolean", "description": "仅 draft，用户明确要求发送时才为 true，仍需单独确认"},
                "expect": {**_TEXT, "description": "点击后应出现的标签，超时停止"},
                "ocr": {"type": "boolean", "description": "仅 observe/click/wait，按画面文字定位，不能用于填写"},
            }}}},
}

_PRIVATE = re.compile(r"口令|密码|验证码|密钥|私钥|助记词|令牌|凭据|银行卡|支付|网银|钱包|登录|登陆|"
                      r"password|passcode|secret|token|api.?key|sign.?in|log.?in|wallet|keepass|bitwarden|1password", re.I)
_RISK = re.compile(r"删除|移除|清空|卸载|格式化|覆盖|替换|重置|退出|关闭|结束任务|付款|购买|下单|转账|"
                   r"授权|许可|同意|允许|确定|确认|继续|发送|发出|发布|分享|提交|上传|安装|执行|运行|下载|"
                   r"delete|remove|clear|erase|format|reset|quit|close|overwrite|replace|pay|buy|purchase|"
                   r"transfer|allow|accept|approve|agree|confirm|continue|send|post|share|submit|upload|"
                   r"install|execute|download|^(?:ok|yes|run|是|好)$", re.I)
_SHELL = re.compile(r"^(?:cmd|powershell(?:_ise)?|pwsh|windowsterminal|conhost|regedit|taskmgr|consent|"
                    r"credentialuibroker|logonui|mmc|rundll32|mintty|wscript|cscript|msiexec)\.exe$", re.I)


class Stop(Exception):
    """预期内的安全停止，文案可直接返回聊天。"""


class PlanError(Stop):
    """计划或目标不可用，尚未执行，也不属于权限拒绝。"""


class WindowMissing(PlanError):
    """应用可能尚在启动，只对未找到窗口的情况允许短暂等待。"""


class UnverifiedAction(Stop):
    """调用已经发出，无法确认应用最终状态。"""


class Replan(Stop):
    def __init__(self, observation):
        super().__init__("未找到目标，尚未执行点击，请根据最新观察重新规划")
        self.observation = observation


def key(s):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", s)).casefold()


def region_of(point, width, height):
    x, y = point
    if not (0 <= x < width and 0 <= y < height):
        return "未知"
    return (("左上", "中上", "右上"), ("左中", "中央", "右中"),
            ("左下", "中下", "右下"))[3 * y // height][3 * x // width]


def private(s):
    return bool(_PRIVATE.search(key(s)) or re.search(r"@|\d{6,}|[A-Za-z0-9_-]{28,}", s))


def unsafe(s):
    return private(s) or bool(_RISK.search(key(s).replace("&", "")))


@dataclass(frozen=True)
class Window:
    hwnd: int
    pid: int
    title: str
    exe: str
    started: float
    # 托管窗口以外框切换前台，控件属于内容进程。两者的身份一并参与确认和复核。
    content_hwnd: int = 0
    host_pid: int = 0
    host_started: float = 0


def is_wechat(window):
    return window.exe.casefold() in {"weixin.exe", "wechat.exe"}


def _calculator_clear(step):
    return (step["action"] == "click" and not step.get("ocr") and
            step.get("target") in {"#clearButton", "清除", "Clear", "C"} and
            key(step["window"]).removesuffix(".exe") in {"计算器", "计数器", "calculator", "calculatorapp", "calc"})


TASK_ACTIONS = frozenset({"observe", "wait", "focus", "click", "input"})
TASK_MAX_STEPS = 12
TASK_TTL_SECONDS = 60


def task_authorizable(steps):
    """判断一组普通 UIA 操作能否纳入一次有界任务授权。"""
    if not steps or len(steps) > TASK_MAX_STEPS:
        return False
    try:
        validate(steps)
    except Stop:
        return False
    return all(step.get("action") in TASK_ACTIONS and not manual_notepad(step)
               and not (step.get("action") == "click" and step.get("ocr")) for step in steps)


class DesktopTaskChoice:
    """由桌面任务确认返回，表示同意一次有界的普通窗口操作。"""


class VisionChoice:
    """明确同意向指定模型提交指定窗口。"""


class VisionPrompt(str):
    """与普通本地识别区分。"""


class DesktopTaskPrompt(str):
    """本地确认界面展示任务目标和有界操作范围。"""


class DesktopTaskAuthorization:
    """限制普通桌面操作的请求、窗口、目标及执行时长。"""
    def __init__(self):
        self.lock = threading.Lock()
        self.windows = frozenset()
        self.remaining = 0
        self.until = 0
        self.root = None
        self.goal = None

    def revoke(self):
        with self.lock:
            self.remaining = self.until = 0
            self.windows = frozenset()
            self.root = self.goal = None

    def authorize(self, root, steps, scope, goal):
        windows = frozenset(scope.values())
        with self.lock:
            if not task_authorizable(steps) or not windows or not goal:
                self.remaining = self.until = 0
                self.windows = frozenset()
                self.root = self.goal = None
                return None
            now = time.monotonic()
            self.root, self.windows, self.goal = root, windows, goal
            self.until = now + TASK_TTL_SECONDS
            self.remaining = TASK_MAX_STEPS - len(steps)
            return self.until

    def reserve(self, root, steps, scope, goal):
        windows = frozenset(scope.values())
        with self.lock:
            if not task_authorizable(steps) or not windows:
                self.remaining = self.until = 0
                self.windows = frozenset()
                self.root = self.goal = None
                return None
            if (self.root != root or self.goal != goal or not windows <= self.windows
                    or self.remaining < len(steps) or time.monotonic() >= self.until):
                self.remaining = self.until = 0
                self.windows = frozenset()
                self.root = self.goal = None
                return None
            self.remaining -= len(steps)
            return self.until


@dataclass(frozen=True)
class MusicOptions:
    launch: bool = False
    play: bool = False


@dataclass(frozen=True)
class DesktopPlan:
    binding: tuple
    scope: dict
    expires: float | None = None
    task_goal: str = ""
    review: object = None
    adapter: object = None
    choice: object = None
    vision: object = None
    music: MusicOptions | None = None


def validate(steps):
    from jsonschema import Draft7Validator
    if not Draft7Validator(SCHEMA).is_valid({"steps": steps}):
        raise PlanError("请提供 1 到 12 步有效的桌面操作，每步需要窗口和操作类型。")
    for i, step in enumerate(steps, 1):
        op = step["action"]
        prefix = f"第 {i} 步"
        for field, s in step.items():
            if op == "draft" and field == "text":
                s = s.replace("\n", " ")
            if isinstance(s, str) and (not s.strip() or not s.isprintable()):
                raise PlanError(prefix + "只允许可见的单行文字。")
        if op in MUSIC_ACTIONS:
            if (len(steps) != 1 or set(step) != {"window", "action"}
                    or app_name(step["window"]) != "网易云音乐"):
                raise PlanError("暂停或关闭只能单独操作网易云音乐主窗口。")
            continue
        if op == "search":
            if (len(steps) != 1 or set(step) != {"window", "action", "text"}
                    or app_name(step["window"]) not in SEARCH_APPS):
                raise PlanError("搜索需单独一步，窗口填 Edge、Chrome 或网易云音乐，text 填本轮指定的搜索词。")
            if private(step["text"]) or len(step["text"]) > 200:
                raise Stop("请使用不含敏感信息且不超过 200 字的搜索词。")
            continue
        if op == "vision":
            if len(steps) != 1 or set(step) != {"window", "action", "target"}:
                raise PlanError("视觉识别需要单独指定一个窗口和要核对的界面元素。")
            if private(step["window"]) or unsafe(step["target"]):
                raise Stop("不提供敏感窗口或高风险控件的视觉定位。")
            continue
        if op == "draft":
            if (len(steps) != 1 or not {"target", "text"} <= step.keys()
                    or step.keys() - {"window", "action", "target", "text", "send"}):
                raise PlanError("请单独提供消息草稿、窗口和收件对象。")
            if any(private(step[k]) for k in ("window", "text", "target")):
                raise Stop("请不要在桌面草稿中包含敏感信息。")
            continue
        if "send" in step:
            raise PlanError("只有独立的消息草稿可以请求发送。")
        if op in ("click", "input", "wait") and "target" not in step:
            raise PlanError(prefix + "缺少目标名称或控件 ID。")
        if op in ("focus", "observe") and "target" in step:
            raise PlanError(prefix + "只需指定窗口，不能指定目标控件。")
        if op == "input" and "text" not in step:
            raise PlanError(prefix + "缺少填写内容。")
        if op == "input" and len(step["text"]) > 300:
            raise PlanError(prefix + "普通输入最多 300 字。")
        if op == "input" and step["target"] == PICK_EDITOR and len(steps) != 1:
            raise PlanError("手动选择输入区需要单独一步。")
        if op != "input" and "text" in step:
            raise PlanError(prefix + "不是填写操作，不能附带填写内容。")
        if "expect" in step and op != "click":
            raise PlanError(prefix + "只有点击操作可以指定预期结果。")
        if step.get("ocr") and op in ("input", "focus"):
            raise PlanError(prefix + "不能用文字识别填写输入框或切换窗口。")
        if private(step["window"]):
            raise Stop(prefix + "窗口名称含敏感信息，请改用应用名或不含隐私的标题片段。")
        if private(step.get("text", "")):
            raise Stop(prefix + "填写内容可能包含敏感信息，未输入。")
        if op in ("click", "input") and unsafe(step["target"]) and not _calculator_clear(step):
            raise Stop(prefix + "目标控件涉及敏感信息、外发、支付、删除、授权或执行，未操作。")
    if len({step["window"] for step in steps}) > 4:
        raise PlanError("一次最多指定 4 个窗口。")


def _visible_title(w):
    # 标题原文仍用于冻结窗口身份。仅处理 Edge 自带的品牌后缀，不移除网页标题中的控制字符。
    if w.exe.casefold() == "msedge.exe" and w.title.endswith("Microsoft\u200b Edge"):
        return w.title.removesuffix("Microsoft\u200b Edge") + "Microsoft Edge"
    return w.title


def manual_notepad(step):
    return (step["action"] == "input" and step.get("target") == PICK_EDITOR
            and key(step["window"]) in {"记事本", "notepad", "notepad.exe"})


def _notepad_after_input(window, text, device):
    # 仅用于写入后回读。原始绑定不变，下一步仍须核实原窗口和标题。
    if window.exe.casefold() != "notepad.exe":
        return False
    if not window.title.startswith("*") and device.same_window(replace(window, title="*" + window.title)):
        return True
    # 新建的空白标签会以首行命名。只接受完整匹配的已确认原文及相同的程序后缀。
    name, sep, app = window.title.removeprefix("*").rpartition(" - ")
    if app not in ("Notepad", "记事本") or not re.fullmatch(r"(?:Untitled|无标题|未命名)(?: \d+)?", name):
        return False
    return device.same_window(replace(window, title="*" + text + sep + app))


def bind(steps, windows, foreground):
    validate(steps)
    if steps[0]["action"] == "search" and app_name(steps[0]["window"]) in BROWSERS:
        return {}
    scope = {}
    for index, step in enumerate(steps, 1):
        name = step["window"]
        if name in scope:
            continue
        query = key(name)
        app = app_name(name)
        if name == "当前窗口":
            found = [w for w in windows if w.hwnd == foreground]
        elif app in PROCESSES:
            # 本地化标题可能只有英文，网页标题也可能恰好叫“记事本”。应用名仅匹配对应进程。
            found = [w for w in windows if w.exe.casefold() in PROCESSES[app]]
        else:
            found = [w for w in windows if query == key(w.title)]
            if not found and len(query) >= 2:
                found = [w for w in windows if query in key(w.title)
                         or query in (w.exe.casefold(), w.exe.casefold().removesuffix(".exe"))]
        # 确认前只回显内置应用名，不把真实标题或模型传入的任意文本带回聊天。
        label = app or "目标"
        if not found:
            if manual_notepad(step):
                # 单步且明确要求手选。等 F8 时再绑定前台记事本，不能用其他程序的同名标题。
                return {}
            raise WindowMissing(f"第 {index} 步未找到可用的{label}窗口。请打开窗口，确认未最小化并核对标题。")
        if len(found) > 1:
            raise PlanError(f"第 {index} 步匹配到多个{label}窗口。请指定唯一的窗口标题，或将其他同名窗口最小化。")
        w = found[0]
        title = _visible_title(w)
        if _SHELL.match(w.exe):
            raise Stop(f"第 {index} 步匹配到了终端或系统管理窗口，请核对目标应用。")
        if private(title) or private(w.exe):
            raise Stop(f"第 {index} 步窗口标题或进程名含敏感信息，请切换到空白页面后重试。")
        if not title.isprintable():
            raise Stop(f"第 {index} 步窗口标题含无法核对的隐藏字符，请切换到普通页面后重试。")
        scope[name] = w
    return scope


def check_input_targets(steps, scope, no_edits):
    """只复用同一轮、同一窗口的负面观察。导航或重新观察后必须以新界面为准。"""
    missing = set(no_edits)
    for i, step in enumerate(steps, 1):
        if step["action"] == "search" or (not scope and manual_notepad(step)):
            continue
        window = scope[step["window"]]
        if is_wechat(window) and step["action"] == "click" and (
                not step.get("ocr") or key(step.get("expect", "")) != key(step["target"])):
            raise PlanError("微信切换会话需按画面文字定位，并用同一名称核对右上区域。发送请用消息草稿。")
        if step["action"] == "input" and is_wechat(window):
            raise PlanError("微信不能通过普通输入核实当前聊天，请改用消息草稿。")
        if step["action"] == "input" and window in missing and step.get("target") != PICK_EDITOR:
            raise PlanError(f"第 {i} 步未执行。刚才未找到可定位的输入框，无法填写。"
                            "若界面已变化，请重新识别窗口。")
        if step["action"] in ("click", "wait", "observe", "focus"):
            missing.discard(window)


def remember_inputs(steps, scope, results, no_edits):
    for step, result in zip(steps, results, strict=True):
        if step["action"] == "search" or (not scope and manual_notepad(step)):
            continue
        window = scope[step["window"]]
        no_edits.discard(window)
        if step["action"] == "observe" and isinstance(result, dict) and result.get("输入框候选数") == 0:
            no_edits.add(window)


def confirmation(steps, scope, task_goal="", *, music=None):
    if steps[0]["action"] in MUSIC_ACTIONS:
        if steps[0]["action"] == "close_music":
            return "正常关闭网易云音乐主窗口。按客户端设置可能收到托盘，音乐可能继续播放。不会强制结束进程。"
        return "暂停网易云音乐当前播放。若已经暂停，不会再次点击。"
    if manual_notepad(steps[0]):
        if scope:
            w = scope[steps[0]["window"]]
            intro = f"记事本（进程 {w.pid}），当前为「{w.title}」。可在此窗口切换或新建空白页。"
        else:
            intro = "没有可用的记事本窗口。允许后将启动系统记事本，可能恢复之前的标签页。"
        return (f"{intro}\n\n"
                f"填写内容　{steps[0]['text']}\n\n"
                "请在 15 秒内打开空白文档，点击正文区，按 F8 选定。只填写此时位于前台的记事本空白正文。"
                "不会保存文件。按 Esc 取消。")
    if steps[0]["action"] == "search":
        app = app_name(steps[0]["window"])
        query = steps[0]["text"]
        if app == "网易云音乐":
            w = scope.get(steps[0]["window"])
            if not w and not (music and music.launch):
                raise WindowMissing("请先打开网易云音乐主窗口。")
            start = (f"使用网易云音乐主窗口（{w.exe}，进程 {w.pid}）。" if w
                     else "将启动或恢复网易云音乐主窗口。")
            action = ("播放综合页单曲区的第一首，仅在歌名完全匹配时操作。"
                      "可能改变播放队列并留下播放记录。" if music and music.play else "只核对搜索结果，不播放。")
            return (f"{start}\n\n搜索词　{query}\n\n已有对应结果时直接复用，否则提交一次搜索，"
                    f"可能替换上一条已提交的搜索词并留下搜索记录。{action}按 Esc 停止。")
        if app == "Chrome":
            return (f"在 Google Chrome 独立访客窗口向必应提交一次搜索网址。\n\n搜索词　{query}\n\n"
                    "只核对访客标识、地址栏域名和搜索词，不读取其他标签或结果正文。Esc 可停止，提交后无法撤回。")
        return ("将打开 Microsoft Edge 新访客窗口，在必应搜索框填写并提交一次下列搜索词。\n\n"
                f"搜索词　{steps[0]['text']}\n\n"
                "搜索词将发送至必应。只核对搜索页地址，不读取其他标签或返回网页正文。Esc 可停止，已提交的搜索无法撤回。")
    lines = ["任务目标", task_goal.strip()[:500] or "完成下列桌面操作", "",
             "操作范围"]
    lines.extend(f"  · {_visible_title(w)}（{w.exe}）" for w in dict.fromkeys(scope.values()))
    lines.extend(["", "允许后，本轮可在以上窗口完成普通识别、点击与空白输入。",
                  "授权限 60 秒、最多 12 步。发送、付款、删除、授权及视觉模型提交不在此范围内。",
                  "界面摘要会返回当前聊天模型，截图仅在本机内存处理。按 Esc 可停止，已执行步骤无法自动撤销。", "",
                  "当前操作计划"])
    if any(s["action"] == "focus" or (s["action"] == "click" and s.get("ocr")) for s in steps):
        lines.append("允许后请在 5 秒内将目标窗口切到前台，并保持目标位置无遮挡。")
    if any(s["action"] == "input" and s["target"] == PICK_EDITOR for s in steps):
        lines.append("允许后请在 15 秒内核对目标窗口，点入空白编辑区，按 F8 确认填写。Esc 取消。")
    lines.append("")
    for index, step in enumerate(steps, 1):
        w = scope[step["window"]]
        lines.append(f"{index}. {_visible_title(w)}")
        line = "    " + ACTIONS[step["action"]] + " " + step.get("target", "")
        if _calculator_clear(step):
            line = "    清零标准计算器当前算式（C），不删除历史"
        if "text" in step:
            line += f'  填入「{step["text"]}」'
        if step.get("ocr"):
            line += "（按画面文字定位）"
        if "expect" in step:
            line += "，等待「" + step["expect"] + "」"
            if is_wechat(w):
                line += "（仅核对右上区域文字，不能证明会话身份）"
        lines.append(line)
    return "\n".join(lines)


def _observe(device, window, ocr, check):
    nodes = device.scan(window, ocr)
    check()
    app = window.exe.casefold()
    if app == "calculatorapp.exe" and not ocr:
        # 历史列表可能含有以前的算式，既不作为核对依据，也不回传给模型。
        nodes = [n for n in nodes if n.role == "按钮" or n.automation_id in
                 {"CalculatorResults", "CalculatorExpression", "Header"}]
    elif app == "notepad.exe" and not ocr:
        nodes = [n for n in nodes if n.role != "选项卡"]
    frame = {"关闭", "最小化", "最大化", "还原", "Close", "Minimize", "Maximize", "Restore"}
    manual = not ocr and not is_wechat(window) and any(
        n.role == "输入框" and not (n.name or n.automation_id) for n in nodes)
    # 自动回退到整窗 OCR 会重新带入刚过滤的历史或其他文档标题。
    fallback = not ocr and app not in {"calculatorapp.exe", "notepad.exe"} and not manual and not any(
        (n.name or n.automation_id) and n.name not in frame for n in nodes)
    if fallback:
        nodes = device.scan(window, True)
        check()
    labels = [n for n in nodes if (n.name or n.automation_id)
              and not private(n.name) and not private(n.automation_id)]
    if not labels and not manual:
        raise Stop("没有识别到可用控件或文字")
    # 不读取编辑框正文。是否为空、可写和写入后是否一致，必须在实际填写时核实。
    edits = [n for n in labels if n.role == "输入框" and not is_wechat(window)
             and not unsafe(n.name) and not unsafe(n.automation_id)]
    if ocr:
        hint = "本次只识别了画面文字，未检查输入框。文字不能用于填写。"
    elif is_wechat(window):
        hint = "普通输入无法核实微信会话，使用 draft 核对草稿。不要把搜索框当聊天输入区。"
    elif manual and not edits:
        hint = "发现可编辑区域，但没有可自动定位的名称或 ID。填写时可用「用户选定」，用户点入空白编辑区后按 F8 核对。"
    elif not edits:
        hint = "未找到可定位的输入框。不要猜名称或尝试填写，可在聊天里提供草稿。"
    else:
        hint = "仅可用输入框的名称或 ID 尝试填写，是否空白、可写尚未验证。"
    # 先保留输入框，避免被前 40 项普通文字挤掉。
    visible = edits + [n for n in labels if n.role != "输入框"]
    if not visible and not manual:
        raise Stop("没有识别到可用控件或文字")
    return {"识别方式": "OCR" if ocr or fallback else "控件",
            "输入框候选数": None if ocr else len(edits), "可手动选定编辑区": manual, "填写说明": hint,
            "界面数据": [n.summary() for n in visible[:40]]}


def _calculator_value(label):
    match = re.fullmatch(r"(?:显示为|displayis)?([0-9]{1,5}|[1-9][0-9]?,[0-9]{3})", key(label))
    return match[1].replace(",", "") if match else None


def _formula(label):
    text = re.sub(r"^(?:表达式为|expressionis)", "", key(label))
    return re.sub(r"(?<![0-9.,])([1-9][0-9]?),([0-9]{3})(?![0-9.,])", r"\1\2", text)


@dataclass(frozen=True)
class _CalculatorState:
    display: str
    formula: str

    @classmethod
    def read(cls, nodes):
        values = [n.name for n in nodes if n.role == "文字" and n.automation_id == "CalculatorResults"]
        formulas = [n.name for n in nodes if n.role == "文字" and n.automation_id == "CalculatorExpression"]
        if len(values) > 1 or len(formulas) > 1:
            raise Stop("无法确定唯一的计算器显示区和表达式")
        if len(values) == 1 and (value := _calculator_value(values[0])) is not None:
            return cls(value, _formula(formulas[0]) if formulas else "")
        return None

    def after(self, button, expect, *, after_plus):
        # Windows 按加号后只改变表达式，下一位会替换左操作数。按等号后两栏须同时吻合。
        pending = re.fullmatch(r"([0-9]{1,5})\+", self.formula)
        digit = re.fullmatch(r"num([0-9])Button", button)
        if button == "backSpaceButton":
            if self.formula.endswith("="):
                raise Stop(f"计算器显示的是运算结果 {self.display}，退格只能清掉表达式，不能删掉末位，未按键")
            if self.formula or self.display == "0":
                raise Stop("当前不是可核对的整数输入状态，未按退格")
            result = _CalculatorState(self.display[:-1] or "0", "")
        elif digit and (not self.formula or pending):
            prefix = "" if self.display == "0" or after_plus else self.display
            result = _CalculatorState(prefix + digit[1], self.formula)
        elif button == "plusButton" and not self.formula:
            result = _CalculatorState(self.display, self.display + "+")
        elif button == "equalButton" and pending:
            result = _CalculatorState(str(int(pending[1]) + int(self.display)), self.formula + self.display + "=")
        else:
            return None
        if len(result.display) > 5:
            raise Stop("计算器显示超出可核对的整数范围")
        if result == self:
            raise Stop("点击前后显示相同，无法核实此次按键")
        if expect and not (
            (_calculator_value(expect) == result.display and self.display != result.display)
            or (_formula(expect) == result.formula and self.formula != result.formula)
            or (button == "plusButton" and key(expect) == "+")
        ):
            raise Stop("指定的预期与计算器当前算式不符")
        return result


def _matching_nodes(nodes, label, action, *, calculator):
    # 中文版把按键 7 读作“七”。数字预期只核对显示区，不能命中按键本身或历史记录。
    if calculator and action == "click":
        if label in ("C", "Clear", "清除", "#clearButton"):
            return [n for n in nodes if n.role == "按钮" and n.automation_id == "clearButton"]
        digit = re.fullmatch(r"(?:数字)?([0-9])", key(label))
        if digit:
            return [n for n in nodes if n.role == "按钮" and n.automation_id == f"num{digit[1]}Button"]
        symbol = {"+": "plusButton", "=": "equalButton", "退格": "backSpaceButton",
                  "backspace": "backSpaceButton", "⌫": "backSpaceButton"}.get(key(label))
        if symbol:
            return [n for n in nodes if n.role == "按钮" and n.automation_id == symbol]
    if calculator and action == "wait" and (value := _calculator_value(label)) is not None:
        displays = [n for n in nodes if n.role == "文字" and n.automation_id == "CalculatorResults"]
        if len(displays) > 1:
            raise Stop("无法确定唯一的计算器显示区")
        return [n for n in displays if _calculator_value(n.name) == value]
    return [n for n in nodes if n.matches(label, action)]


def run_steps(steps, scope, device, *, timeout=25, clock=time.monotonic, sleep=time.sleep):
    """每一步都重新定位。命令只来自已确认的计划，界面内容只参与匹配和结果展示。"""
    validate(steps)
    deadline = clock() + timeout
    if steps[0]["action"] in ("draft", "vision", "search"):
        raise Stop("草稿、搜索和视觉识别必须使用独立确认，不能通过普通桌面步骤执行")
    results = []
    calculator_steps = {}

    def check(*, after_input=False):
        if clock() >= deadline or device.cancelled():
            raise Stop("已取消或执行超时")
        if not device.same_window(window):
            if after_input and _notepad_after_input(window, step["text"], device):
                return
            raise Stop("窗口已关闭、标题或进程发生变化")

    def wait_foreground():
        # 确认弹窗会短暂占用前台。等待用户主动切回，再从头读取目标位置。
        until = min(deadline, clock() + 5)
        while not device.foreground(window):
            check()
            if clock() >= until:
                raise Stop("目标窗口未切到前台，未点击")
            sleep(.1)
        check()

    def locate(label, action, expect=None, *, clicked_id=""):
        until = min(deadline, clock() + 3)
        calculator = window.exe.casefold() == "calculatorapp.exe" and not ocr
        while True:
            check()
            nodes = device.scan(window, ocr)
            check()
            if isinstance(label, _CalculatorState):
                if _CalculatorState.read(nodes) == label:
                    return None, None
                if clock() >= until:
                    current = _CalculatorState.read(nodes)
                    if clicked_id == "backSpaceButton" and current:
                        raise Stop(f"已按退格，计算器仍显示 {current.display}，未核实末位删除")
                    raise Stop("未核实计算器的显示值和表达式")
                sleep(.08)
                continue
            matches = _matching_nodes(nodes, label, action, calculator=calculator)
            if is_wechat(window) and ocr and action == "wait":
                matches = [n for n in matches if n.area == "右上"]
                if len(matches) > 1:
                    raise Stop("会话标题区域有多个同名目标")
            if is_wechat(window) and action == "click":
                matches = [n for n in matches if n.area == "左侧"]
            if action != "wait" and len(matches) > 1:
                raise Stop("有多个同名目标，请指定唯一控件")
            if matches:
                if action == "click" and _calculator_clear(step):
                    node = matches[0]
                    if (not calculator or node.role != "按钮" or node.automation_id != "clearButton"
                            or node.name not in ("清除", "Clear", "C") or not any(
                                n.automation_id == "Header" and key(n.name) in ("标准计算器模式", "standardcalculatormode")
                                for n in nodes)):
                        raise Stop("未核实标准计算器的清零键")
                    if expect and _calculator_value(expect) != "0":
                        raise Stop("清零键只允许核对显示值 0")
                    return node, _CalculatorState("0", "")
                if expect and any(not is_wechat(window) or not ocr or n.area == "右上"
                                  for n in _matching_nodes(nodes, expect, "wait", calculator=calculator)):
                    raise Stop("预期文字在点击前就已出现，请选用点击后才出现的标志")
                if calculator and action == "click" and matches[0].role == "按钮":
                    state = _CalculatorState.read(nodes)
                    if not state and matches[0].automation_id == "backSpaceButton":
                        raise Stop("无法读取计算器的整数显示，未按退格")
                    previous, last_key = calculator_steps.get(window, (None, None))
                    if previous and previous != state:
                        raise Stop("计算器在两步之间发生变化")
                    if state:
                        after_plus = last_key == "plusButton" or (
                            last_key is None and state.formula == state.display + "+")
                        expect = state.after(matches[0].automation_id, expect, after_plus=after_plus) or expect
                return matches[0], expect
            if clock() >= until:
                if action == "input":
                    raise Stop("未找到指定的输入框，画面文字不能用于填写")
                if action == "click" and i == 1:
                    raise Replan(_observe(device, window, ocr, check))
                raise Stop("未找到目标或结果未出现")
            sleep(.15)

    for i, step in enumerate(steps, 1):
        op, ocr = step["action"], step.get("ocr", False)
        dispatched = False
        try:
            deferred = manual_notepad(step)
            if deferred:
                if clock() >= deadline or device.cancelled():
                    raise Stop("已取消，未填写记事本")
                original = scope.get(step["window"])
                chosen = device.pick_notepad(launch=not original)
                if not chosen or chosen.exe.casefold() != "notepad.exe":
                    raise Stop("按 F8 时前台不是记事本，未填写")
                if original and replace(original, title=chosen.title) != chosen:
                    raise Stop("请在确认过的记事本窗口选择空白页，未填写其他窗口")
                window = bind(steps, [chosen], chosen.hwnd)[step["window"]]
            else:
                window = scope[step["window"]]
            check()
            if is_wechat(window) and op == "click" and (
                    not ocr or key(step.get("expect", "")) != key(step["target"])):
                raise Stop("微信切换需要核对目标名称及区域")
            if op == "observe":
                result = _observe(device, window, ocr, check)
            elif op == "focus":
                device.focus(window)
                wait_foreground()
                dispatched = True
                result = "已切换窗口"
            elif op == "wait":
                locate(step["target"], op)
                result = "右上区域已出现目标文字，未核实会话身份" if is_wechat(window) and ocr else "目标已出现"
            else:
                if op == "input" and is_wechat(window):
                    raise Stop("微信聊天请通过草稿核实目标")
                if op == "click" and ocr:
                    wait_foreground()
                expect = step.get("expect")
                if deferred:
                    node = device.selected_editor(window, document_only=True)
                elif op == "input" and step["target"] == PICK_EDITOR:
                    node = device.pick_editor(window, check)
                else:
                    node, expect = locate(step["target"], op, expect)
                if _calculator_clear(step) and expect == _CalculatorState("0", ""):
                    if _CalculatorState.read(device.scan(window, False)) == expect:
                        check()
                        calculator_steps[window] = (expect, node.automation_id)
                        results.append("计算器已经清零，未重复按键")
                        continue
                elif unsafe(node.name) or unsafe(node.automation_id):
                    raise Stop("目标属于敏感控件")
                check()
                device.act(window, node, step, check)
                dispatched = True
                check(after_input=op == "input")
                if expect:
                    locate(expect, "wait", clicked_id=node.automation_id)
                    result = ("右上区域已出现预期文字，未核实会话身份" if is_wechat(window) and ocr
                              else "已核对预期结果")
                    if isinstance(expect, _CalculatorState):
                        calculator_steps[window] = (expect, node.automation_id)
                        if node.automation_id in ("equalButton", "backSpaceButton"):
                            result += "，计算器显示为 " + expect.display
                    else:
                        calculator_steps.pop(window, None)
                    if is_wechat(window) and any(s["action"] in ("click", "input") for s in steps[i:]):
                        raise UnverifiedAction("仅核对了标题位置，未确认会话身份，已停止接下来的点击或填写")
                elif op == "input":
                    result = "已核对输入内容"
                else:
                    device.scan(window, ocr)
                    check()
                    if any(s["action"] in ("click", "input") for s in steps[i:]):
                        raise UnverifiedAction("点击缺少可核对的预期结果，已停止后续点击或填写")
                    result = "已尝试点击，未核实界面是否切换或任务是否完成"
            results.append(result)
        except Replan:
            raise
        except Stop as exc:
            uncertain = dispatched or isinstance(exc, UnverifiedAction)
            effect = "当前步可能已生效，请核对界面" if uncertain else "当前步未完成"
            error = UnverifiedAction if uncertain else Stop
            reason = str(exc).rstrip("。")
            raise error(f"第 {i} 步停止，{reason}。已完成 {len(results)} 步，{effect}，勿自动重试。") from exc
    return results
