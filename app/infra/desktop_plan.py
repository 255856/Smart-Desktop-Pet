"""限定窗口的桌面操作。确认前冻结窗口身份，确认后只在绑定的窗口内重新识别。"""
from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass
import re
import time
import unicodedata

current_plan = ContextVar("confirmed_desktop_plan", default=None)
ACTIONS = {"observe": "识别界面", "click": "点击", "input": "填写空白输入框", "wait": "等待出现", "focus": "切到前台"}
_TEXT = {"type": "string", "minLength": 1, "maxLength": 100}
SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["steps"],
    "properties": {"steps": {"type": "array", "minItems": 1, "maxItems": 12,
        "description": "按顺序执行。每步指定已打开的窗口，跨应用直接更换 window。",
        "items": {"type": "object", "additionalProperties": False, "required": ["window", "action"],
            "properties": {
                "window": {**_TEXT, "description": "唯一的标题片段、程序名或「当前窗口」"},
                "action": {"type": "string", "enum": list(ACTIONS)},
                "target": {**_TEXT, "description": "click/input/wait 必填，控件准确名称，或 #自动化ID"},
                "text": {"type": "string", "minLength": 1, "maxLength": 300, "description": "仅 input，普通单行文本"},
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


class UnverifiedAction(Stop):
    """调用已经发出，无法确认应用最终状态。"""


def key(s):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", s)).casefold()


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


def validate(steps):
    from jsonschema import Draft7Validator
    if not Draft7Validator(SCHEMA).is_valid({"steps": steps}):
        raise PlanError("请提供 1 到 12 步有效的桌面操作，每步需要窗口和操作类型。")
    for i, step in enumerate(steps, 1):
        op = step["action"]
        prefix = f"第 {i} 步"
        for s in step.values():
            if isinstance(s, str) and (not s.strip() or not s.isprintable()):
                raise PlanError(prefix + "只允许可见的单行文字。")
        if op in ("click", "input", "wait") and "target" not in step:
            raise PlanError(prefix + "缺少目标名称或控件 ID。")
        if op in ("focus", "observe") and "target" in step:
            raise PlanError(prefix + "只需指定窗口，不能指定目标控件。")
        if op == "input" and "text" not in step:
            raise PlanError(prefix + "缺少填写内容。")
        if op != "input" and "text" in step:
            raise PlanError(prefix + "不是填写操作，不能附带填写内容。")
        if "expect" in step and op != "click":
            raise PlanError(prefix + "只有点击操作可以指定预期结果。")
        if step.get("ocr") and op in ("input", "focus"):
            raise PlanError(prefix + "不能用文字识别填写输入框或切换窗口。")
        if private(step["window"]) or private(step.get("text", "")) or (
                op in ("click", "input") and unsafe(step["target"])):
            raise Stop("不操作敏感信息、外发、支付、删除、授权或执行类控件。")
    if len({step["window"] for step in steps}) > 4:
        raise PlanError("一次最多指定 4 个窗口。")


def bind(steps, windows, foreground):
    validate(steps)
    scope = {}
    for name in dict.fromkeys(s["window"] for s in steps):
        if name == "当前窗口":
            found = [w for w in windows if w.hwnd == foreground]
        else:
            found = [w for w in windows if key(name) == key(w.title)]
            if not found and len(key(name)) >= 2:
                found = [w for w in windows if key(name) in key(w.title)
                         or key(name) in (w.exe.casefold(), w.exe.casefold().removesuffix(".exe"))]
        if len(found) != 1:
            raise PlanError("窗口未找到或有重名，请打开目标并指定唯一标题。")
        w = found[0]
        if _SHELL.match(w.exe) or private(w.title) or private(w.exe) or not w.title.isprintable():
            raise Stop("不操作终端、系统管理或敏感窗口。")
        scope[name] = w
    return scope


def check_input_targets(steps, scope, no_edits):
    """只复用同一轮、同一窗口的负面观察。导航或重新观察后必须以新界面为准。"""
    missing = set(no_edits)
    for i, step in enumerate(steps, 1):
        window = scope[step["window"]]
        if step["action"] == "input" and window in missing:
            raise PlanError(f"第 {i} 步未执行。刚才未找到可定位的输入框，无法填写。"
                            "若界面已变化，请重新识别窗口。")
        if step["action"] in ("click", "wait", "observe", "focus"):
            missing.discard(window)


def remember_inputs(steps, scope, results, no_edits):
    for step, result in zip(steps, results, strict=True):
        window = scope[step["window"]]
        no_edits.discard(window)
        if step["action"] == "observe" and isinstance(result, dict) and result.get("输入框候选数") == 0:
            no_edits.add(window)


def confirmation(steps, scope):
    lines = ["只操作以下窗口。界面摘要会返回当前聊天模型，截图仅在本机内存处理。",
             "核对每一步，按 Esc 可停止。已执行的步骤无法自动撤销。"]
    if any(s["action"] == "focus" or (s["action"] == "click" and s.get("ocr")) for s in steps):
        lines.append("允许后请在 5 秒内将目标窗口切到前台，并保持目标位置无遮挡。")
    lines.append("")
    for index, step in enumerate(steps, 1):
        w = scope[step["window"]]
        lines.append(f"{index}. {w.title}（{w.exe}，进程 {w.pid}）")
        line = "    " + ACTIONS[step["action"]] + " " + step.get("target", "")
        if "text" in step:
            line += f'  填入「{step["text"]}」'
        if step.get("ocr"):
            line += "（按画面文字定位）"
        if "expect" in step:
            line += "，等待「" + step["expect"] + "」"
        lines.append(line)
    return "\n".join(lines)


def _observe(device, window, ocr, check):
    nodes = device.scan(window, ocr)
    check()
    frame = {"关闭", "最小化", "最大化", "还原", "Close", "Minimize", "Maximize", "Restore"}
    fallback = not ocr and not any((n.name or n.automation_id) and n.name not in frame for n in nodes)
    if fallback:
        nodes = device.scan(window, True)
        check()
    labels = [n for n in nodes if (n.name or n.automation_id)
              and not private(n.name) and not private(n.automation_id)]
    if not labels:
        raise Stop("没有识别到可用控件或文字")
    # 不读取编辑框正文。是否为空、可写和写入后是否一致，必须在实际填写时核实。
    edits = [n for n in labels if n.role == "输入框" and not unsafe(n.name) and not unsafe(n.automation_id)]
    if ocr:
        hint = "本次只识别了画面文字，未检查输入框。文字不能用于填写。"
    elif not edits:
        hint = "未找到可定位的输入框。不要猜名称或尝试填写，可在聊天里提供草稿。"
    else:
        hint = "仅可用输入框的名称或 ID 尝试填写，是否空白、可写尚未验证。"
    # 先保留输入框，避免被前 40 项普通文字挤掉。
    visible = edits + [n for n in labels if n.role != "输入框"]
    if not visible:
        raise Stop("没有识别到可用控件或文字")
    return {"识别方式": "OCR" if ocr or fallback else "控件",
            "输入框候选数": None if ocr else len(edits), "填写说明": hint,
            "界面数据": [n.summary() for n in visible[:40]]}


def run_steps(steps, scope, device, *, timeout=25, clock=time.monotonic, sleep=time.sleep):
    """每一步都重新定位。命令只来自已确认的计划，界面内容只参与匹配和结果展示。"""
    validate(steps)
    deadline = clock() + timeout
    results = []

    def check():
        if clock() >= deadline or device.cancelled():
            raise Stop("已取消或执行超时")
        if not device.same_window(window):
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

    def locate(label, action, expect=None):
        until = min(deadline, clock() + 3)
        while True:
            check()
            nodes = device.scan(window, ocr)
            check()
            matches = [node for node in nodes if node.matches(label, action)]
            if action != "wait" and len(matches) > 1:
                raise Stop("有多个同名目标，请指定唯一控件")
            if matches:
                if expect and any(n.matches(expect, "wait") for n in nodes):
                    raise Stop("预期文字在点击前就已出现，请选用点击后才出现的标志")
                return matches[0]
            if clock() >= until:
                if action == "input":
                    raise Stop("未找到指定的输入框，画面文字不能用于填写")
                raise Stop("未找到目标或结果未出现")
            sleep(.15)

    for i, step in enumerate(steps, 1):
        window = scope[step["window"]]
        op, ocr = step["action"], step.get("ocr", False)
        dispatched = False
        try:
            check()
            if op == "observe":
                result = _observe(device, window, ocr, check)
            elif op == "focus":
                device.focus(window)
                wait_foreground()
                dispatched = True
                result = "已切换窗口"
            elif op == "wait":
                locate(step["target"], op)
                result = "目标已出现"
            else:
                if op == "click" and ocr:
                    wait_foreground()
                node = locate(step["target"], op, step.get("expect"))
                if unsafe(node.name) or unsafe(node.automation_id):
                    raise Stop("目标属于敏感控件")
                check()
                device.act(window, node, step, check)
                dispatched = True
                check()
                if "expect" in step:
                    locate(step["expect"], "wait")
                    result = "已核对预期结果"
                elif op == "input":
                    result = "已核对输入内容"
                else:
                    device.scan(window, ocr)
                    check()
                    result = "已尝试点击，未核实界面是否切换或任务是否完成"
            results.append(result)
        except Stop as exc:
            effect = "当前步可能已生效，请核对界面" if dispatched or isinstance(exc, UnverifiedAction) else "当前步未完成"
            raise Stop(f"第 {i} 步停止，{exc}。已完成 {len(results)} 步，{effect}，勿自动重试。") from exc
    return results
