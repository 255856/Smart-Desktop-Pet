"""基于实际工具结果的答复核对和空答复处理；没有请求循环。"""
import json
import re
from app.agents.tools._core import tool_result_state as _tool_result_state

_EMPTY_REPLY_FALLBACKS = (
    "唔……刚刚没想好怎么说，主人再说一遍好不好？",
    "呜……小汐卡壳啦，主人再叫一次好不好嘛~",
    "诶？刚刚走神了喵……主人再说一遍好不好？",
    "唔喵……脑内一片空白，主人稍等一下下~",
)

_EMPTY_REPLY_FALLBACK = _EMPTY_REPLY_FALLBACKS[0]

_EMPTY_REPLY_FALLBACK_INDEX = 0


_DESKTOP_WRITE = re.compile(
    r"(?:输入框|编辑框|聊天框|搜索框|窗口|微信|QQ)(?:里|中|内|上)?\s*(?:输入(?!法|框)|填入|填写|打字|键入|写入|粘贴)"
    r"|(?:输入到|填到|填入|写入|写进|粘贴到).{0,16}(?:输入框|编辑框|聊天框|搜索框)"
)
_EDITOR_CLAIM = re.compile(
    r"(?:输入框|编辑框|聊天框).{0,8}(?:能|可以|找到了|定位到了|看到了)"
    r"|(?:能|可以|找到|看到|定位到).{0,10}(?:输入框|编辑框|聊天框|填入|填写|打字)"
    r"|(?:已|成功|帮你|帮主人).{0,10}(?:输入|填入|写入|填写|发送|发出)|搞定|完成了"
)


def desktop_write_requested(text):
    """只用于识别结果核对，不授予任何动作权限。"""
    match = _DESKTOP_WRITE.search(text)
    return bool(match and not re.search(r"不要|不用|别|禁止|无需", text[max(0, match.start() - 8):match.start()]))


def checked_input_reply(text, user_text):
    """只过滤填写回执末尾的情绪标签说明，保留用户要求填写的字面内容。"""
    suffix = re.search(
        r"\[[^\[\]\n]{1,60}(?:情绪)?标签(?:只能|应该|必须|要选)[^\[\]\n]{0,60}\]"
        r"(?:\s*(?:情绪)?标签选[^\n]{0,24})?\s*$", text)
    if suffix and suffix[0].split("]")[0] not in user_text:
        return text[:suffix.start()].rstrip() or "已填写并核对输入内容。"
    return text


def receipt_reply(text, receipts):
    """保留其他任务的回答，通过可信回执替换可能超出证据的结论。"""
    notes = []
    # 分句后再筛选，避免长输出上重复匹配整个后缀。
    sentences = re.split(r"(?<=[。！？\n])", text)
    if "send_email" in receipts:
        sentences = [s for s in sentences if not re.search(
            r"收到|送达|收件箱|已读|查收|已发送|发出|发送成功|投递|发件服务器|已阅|对方.{0,5}看到了", s)]
        notes.append("邮件已交给发件服务器，暂时无法确认对方是否收到。")
    if "open_website" in receipts:
        sentences = [s for s in sentences if not re.search(
            r"浏览器|打开|结果页|搜到|找到|搜出|已搜|加载|播放|搜索结果|页面|网页|网址|跳转|搞定", s)]
        notes.append("已请求浏览器打开网址，还没核实页面内容。")
    return "\n".join([*notes, "".join(sentences).strip()]).strip()


def missing_editor_reply(text):
    """仅替换与本轮控件检查相矛盾的说法，保留单列的草稿和追问。"""
    notice = "刚才未找到可定位的输入框，没有填写或发送。"
    kept = []
    for line in text.splitlines():
        if not _EDITOR_CLAIM.search(line) or re.search(r"^(?:草稿|「|“|>)|未找到|找不到|无法填写", line.strip()):
            kept.append(line)
    rest = "\n".join(kept).strip()
    if "未找到" in rest or "找不到" in rest:
        return rest
    return notice + ("\n" + rest if rest else "")


def _next_empty_reply_fallback() -> str:
    """取下一条空回复兜底话术（轮换；连续两次不同）。"""
    global _EMPTY_REPLY_FALLBACK_INDEX
    line = _EMPTY_REPLY_FALLBACKS[
        _EMPTY_REPLY_FALLBACK_INDEX % len(_EMPTY_REPLY_FALLBACKS)]
    _EMPTY_REPLY_FALLBACK_INDEX += 1
    return line

_TOOL_PRETTY = {
    "open_app": "打开应用",
    "open_website": "打开网页",
    "web_search": "联网搜索",
    "add_reminder": "设置提醒",
    "take_screenshot_tool": "截图",
    "calculate": "计算",
    "system_info": "查看系统信息",
    "list_installed_apps": "查看已安装应用",
    "recall_memory": "记忆检索",
    "lookup_email": "核对邮箱",
    "search_mail": "查找邮件",
    "send_email": "发送邮件",
    "click_mouse": "定点点击",
    "desktop_control": "操作桌面",
    "recycle_file": "移入回收站",
}

_APP_NICE = {
    "QQ": "QQ",
    "WeChat": "微信",
    "wechat": "微信",
    "微信": "微信",
    "Bilibili": "B站",
    "bilibili": "B站",
    "b站": "B站",
    "B站": "B站",
    "chrome": "浏览器",
    "Chrome": "浏览器",
    "浏览器": "浏览器",
}

def _tool_ack_sentence(name: str, args: str, result) -> str:
    """工具执行成功但模型没给文字时，按工具类型生成一句角色化确认。

    绝不回显原始 result（可能含 URL / 路径 / JSON）；取消 / 失败如实表达，
    只有确实成功才报喜，避免把"没成功"说成"搞定啦"。

    result 可以是结构化信封（ToolResult）或裸字符串（旧调用方）。
    """
    result_text = _result_text(result)
    try:
        a = json.loads(args or "{}")
    except Exception:
        a = {}
    pretty = _TOOL_PRETTY.get(name, name)
    state = _tool_result_state(result)

    # 用户主动取消
    if state == "cancel":
        return "好的主人，那就不弄啦~"

    if name == "desktop_control":
        return "已执行确认的桌面步骤，请核对目标窗口。" if state == "ok" else "桌面操作已停止，请核对目标窗口。"
    if name in {"send_email", "click_mouse"} and isinstance(result, dict) and result.get("data"):
        return result_text
    if name in {"lookup_email", "search_mail"}:
        return "已完成查询，尚未发送邮件。" if state == "ok" else "请核对联系人和邮件信息，尚未发送邮件。"

    # 工具失败 / 无结果：诚实告知，绝不假装成功
    if state == "fail":
        if name == "open_app":
            target = _APP_NICE.get(str(a.get("app_name", "")).strip(),
                                   str(a.get("app_name", "")).strip())
            return f"好的，我尝试打开{target}了，不过好像没成功，主人帮我看看是不是名字不对？"
        if name == "open_website":
            return "好的，我尝试打开网页了，不过好像没成功，主人帮我看看网址对不对？"
        if name == "web_search":
            return f"唔，{a.get('query', '')}我这边没搜到结果，主人换个关键词试试？"
        if name == "recall_memory":
            return "好的主人，我翻了翻记忆，暂时没找到相关的内容~"
        if name == "add_reminder":
            return "好的，我试着帮主人记提醒了，不过好像没成功，主人再说一遍？"
        return f"好的，我尝试{pretty}了，不过好像没成功……"

    if name == "open_app":
        target = _APP_NICE.get(str(a.get("app_name", "")).strip(),
                               str(a.get("app_name", "")).strip())
        return f"好的，已经帮主人打开{target}啦~"
    if name == "open_website":
        return "已请求浏览器打开网址，还没核实页面内容。"
    if name == "web_search":
        q = a.get("query", "")
        return f"好的主人，{pretty}的结果来啦~" if not q else f"好的主人，{q}的结果来啦~"
    if name == "add_reminder":
        t = a.get("time", "")
        c = a.get("content", "")
        return f"好的，已经帮主人设好提醒啦~{t} {c}"
    if name == "take_screenshot_tool":
        return "好的，已经截好图啦，主人看看桌面~"
    if name == "calculate":
        return f"好的，算好啦：{result_text}"
    if name in ("get_pet_status", "get_pet_stats"):
        return "好的主人，我看看自己的状态~"
    if name == "recall_memory":
        return "好的主人，我翻了翻记忆~"
    if name == "system_info":
        return "好的主人，系统信息来啦~"
    if name == "list_installed_apps":
        return "好的，主人电脑上的应用都在这啦~"
    # 语音是「两段式」的：工具**立刻**返回，音频还在后台合成。
    # 所以这里只能说「我这就去」，**不能说已经好了**（那是骗主人）。
    if name == "mcp_voice_sing":
        return "好的，我去唱一下，等我一会儿~"
    if name == "mcp_voice_speak":
        return "好的，我这就念给主人听~"
    if name == "send_notification":
        return "好的，已经帮主人弹通知啦~"
    return "好的，已经帮主人搞定啦~"

_CANCEL_ERROR_CODES = ("user_cancelled",)

def _result_text(result) -> str:
    """取工具结果文本：信封 → data；裸字符串 → 原样。"""
    if isinstance(result, dict):
        return str(result.get("data") or "")
    return result or ""

def _tool_event_status(env) -> str:
    """工具信封 → 工具事件携带的**权威状态**（'ok' / 'error' / 'denied' / 'cancel'）。

    界面不再从**结果文本**猜成败 —— 文本可能没有「错误：」前缀
    （失败被显示成「完成」），正文也可能碰巧出现「错误：」（成功被显示成「失败」）。
    唯一权威答案是工具信封里的 status。

      · 信封 status 原样带出：ok / error / denied；
      · denied + error_code=user_cancelled（主人主动取消）单独报 cancel ——
        「主人不让做」和「策略拒绝（白名单 / 等级闸）」不是一回事，
        界面要分开显示：前者是「取消」，后者是「失败」。
    """
    if not isinstance(env, dict):
        return "ok"
    status = str(env.get("status") or "ok")
    if status == "denied" and env.get("error_code") in _CANCEL_ERROR_CODES:
        return "cancel"
    return status

_SUCCESS_CLAIM_WORDS = (
    "打开啦", "打开了", "打开好", "已打开", "成功", "搞定", "弄好", "设置好",
    "设好", "已设置", "设了", "启动啦", "启动了", "已启动", "找到了", "已经找到",
    "完成", "帮你打开", "帮你开", "上号", "进去就能", "截好", "算好", "搜好",
    "帮主人打开", "帮主人开", "帮您打开", "帮您开",
    "已经打开", "已经启动", "已经设好", "已经记好",
    "记好啦", "记下啦", "截好啦", "算好啦", "搜好啦", "调好啦", "调好",
)

_ACTION_VERBS = (
    "打开|启动|开启|运行|调出|拉起|设置好|设好|记好|记下|记住|删掉|删除"
    "|截好图?|截图|搜到|查到|算好|调好|发送|复制好|静音|锁屏|添加好|保存好"
)

_ACTION_DONE = (
    "已保存|已发送|已添加|已启动|已设置|已打开|已记录|已复制|已删除|已截"
)

_SUCCESS_CLAIM_RE = re.compile(
    rf"(?:{_ACTION_VERBS})[^，。！？!?、\n]{{0,20}}?"
    r"(?:啦|了|好了|成功|哦|喔|咯)"
    rf"|(?:{_ACTION_DONE})"
)

_ACTION_CLAIM_RE = re.compile(
    r"(?:已经|已|刚|这就|这就给主人)?\s*"
    r"(?:帮你|帮主人|帮您|我|给主人)?\s*"
    rf"(?:{_ACTION_VERBS})[^，。！？!?、\n]{{0,20}}?"
    r"(?:啦|了|好了|成功|哦|喔|咯)"
    rf"|(?:{_ACTION_DONE})"
)

_HONEST_FAIL_RE = re.compile(
    r"(?:没能|没法|无法|未能|未|没|无|不)(?:有)?(?:能|成功|办法|法)?\s*"
    r"(?:打开|启动|开启|运行|调出|拉起|设置|设好|记好|记下|记住|删掉|删除"
    r"|截好|截图|搜到|查到|算好|调好|发送|复制好|保存好|完成|搞定|弄好|找到)"
    r"|(?:打不开|开不了|没成功|没反应|没办到|没装|不支持|不可用|失败|出错"
    r"|错误|抱歉|对不起|取消)"
)

def _final_contradicts_tools(final_text: str, executed_tools: list) -> bool:
    """检测「最后一个关键动作失败/取消，最终答案却报喜且不提失败」的矛盾。

    只看最后一个工具（通常是主人最关心的关键动作），保守判定。
    """
    if not executed_tools:
        return False
    last_name, last_args, last_result = executed_tools[-1]
    if _tool_result_state(last_result) == "ok":
        return False
    if _HONEST_FAIL_RE.search(final_text or ""):
        return False
    return _claims_success(final_text)

def _claims_success(text: str) -> bool:
    """文本是否在断言「某件事已经做完」（纯格式判断）。"""
    if not text:
        return False
    if _HONEST_FAIL_RE.search(text):
        return False
    return any(w in text for w in _SUCCESS_CLAIM_WORDS) or bool(
        _SUCCESS_CLAIM_RE.search(text))

def _claims_unbacked_action(text: str) -> bool:
    """文本是否在断言「我替主人做了某个动作」，而这一轮**没有调过任何工具**。

    判据很硬：没调过工具，就不可能真的做过打开/设置/删除这类事。
    """
    if not text:
        return False
    if _HONEST_FAIL_RE.search(text):
        return False
    return bool(_ACTION_CLAIM_RE.search(text))

def _format_verify_hint(executed_tools: list, force_final: bool = False) -> str:
    """工具执行后，引导模型核实结果并决定「继续调工具」还是「给最终总结」。"""
    lines = []
    for i, (name, _args, result) in enumerate(executed_tools, 1):
        state = _tool_result_state(result)
        mark = {"ok": "成功", "fail": "失败", "cancel": "已取消"}[state]
        if state == "cancel":
            lines.append(f"  {i}. {name}（{mark}）")
            continue
        brief = _result_text(result).replace("\n", " ").strip()
        # 去掉开头重复的状态词（"失败：/错误：/未找到应用…"），避免与括号状态重复
        brief = re.sub(
            r"^(?:错误|失败|无法|未能|未找到应用|未找到|没有找到|找不到)[：:，,。\s]*",
            "", brief).strip()
        if len(brief) > 60:
            brief = brief[:60] + "…"
        lines.append(f"  {i}. {name}（{mark}）：{brief}" if brief
                     else f"  {i}. {name}（{mark}）")
    tool_list = "\n".join(lines)
    if force_final:
        decision = (
            "你已经连续多轮调用工具，**不要再调用任何工具**，直接基于以上结果用中文给主人最终答复；"
            "若结果不足以回答，就如实说明你查到了什么、又有哪些没能查到，不要编造。"
        )
    else:
        decision = (
            "给最终答复前请先在内部核对（核对过程不要写进答复）：\n"
            "  1) 工具是否真的成功？有无失败/取消？\n"
            "  2) 把主人的原话拆成一个个具体要求，逐条对照工具结果——"
            "**只要还有任何一条没被工具结果覆盖，就说明没答完**；\n"
            "  3) 要写进答案的名称/数字/链接/时间是否都来自工具结果？没有结果支撑的一律不写。\n"
            "处理（默认倾向是「还不够，再调一次」）：\n"
            "  - 有工具失败/被取消 → 换个工具、换个参数再试一次；实在不行才如实说明；\n"
            "  - 只调用了一个工具，但主人的要求有多项 → **继续调用其余工具**，"
            "不要用这一条结果概括整件事；\n"
            "  - 结果缺关键信息（时间/地点/名称/数值） → 继续调用工具补齐，"
            "凭印象填空是严重错误；\n"
            "  - 确认每条要求都有工具结果支撑 → 按人设口吻自然作答，**内容不遗漏**，"
            "行文格式由行为层决定。"
        )
    return f"[系统·结果核对] 本轮工具执行结果：\n{tool_list}\n{decision}"

