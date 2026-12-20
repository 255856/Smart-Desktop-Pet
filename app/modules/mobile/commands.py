"""手机上可精确识别的单条音乐指令。只补应用名称，不继承任何授权。"""
import re
from copy import deepcopy
from dataclasses import replace

from app.agents.prompting.intent import desktop_search, linked_desktop_task, music_window_action
from app.infra.desktop_plan import MUSIC_ACTIONS

MOBILE_ACTIONS = ("observe", "search", "wait", "click", "input", "focus", *MUSIC_ACTIONS)


def desktop_tool(tool):
    schema = deepcopy(tool.parameters)
    props = schema["properties"]["steps"]["items"]["properties"]
    props["action"]["enum"] = list(MOBILE_ACTIONS)
    props["window"]["description"] = "明确的应用名称或唯一窗口标题"
    props["target"]["description"] = "click、input、wait 必填，控件名称或 #自动化ID"
    props["text"]["description"] = "search 填原始搜索词，input 只填空白框"
    props.pop("send", None)
    return replace(tool, parameters=schema, description=(
        "手机端操作指定 Windows 窗口，每批先确认。未知控件先 observe，按名称或 #ID 点击。"
        "输入只填普通空白框。Edge、Chrome、网易云音乐用单步 search，text 只填搜索词，"
        "是否播放由用户原话决定。暂停或关闭网易云音乐主窗口用单步 pause_music 或 close_music。"
        "禁止代发聊天、选取当前窗口、手动选区或上传截图。"
    ))


def music_request(text, recent):
    """返回可复核的用户命令和单步计划。疑问、否定、多目标交给原聊天流程。"""
    text = text.strip()
    player = "网易云音乐"
    action = music_window_action(text)
    if action:
        return text, {"window": player, "action": action}
    if not re.fullmatch(r"(?:那|再|请|帮我|给我|你|现在|\s)*"
                        r"(?:暂停(?:一下)?(?:音乐的?播放|音乐|播放)?|"
                        r"(?:(?:打开|在|用|启动)?网易云(?:音乐)?[，, ]*)?搜.{1,220})[。！!吧]*", text):
        return None
    if re.search(r"不|别|取消|[？?]|吗|能否|可否|如果|只搜|只查|如何|怎么|然后.{1,10}再", text):
        return None
    explicit = "网易云" in text.split("搜", 1)[0]
    if not explicit:
        for q in recent:
            if music_window_action(q) or (desktop_search(q) or ("",))[0] == player:
                break
            if not re.fullmatch(r"(?:那|再|请|帮我|给我|你|现在|\s)*暂停(?:一下)?(?:音乐的?播放|音乐|播放)?[。！!吧]*", q):
                return None
        else:
            return None
    if "暂停" in text and "搜" not in text:
        return "暂停网易云音乐", {"window": player, "action": "pause_music"}
    match = re.fullmatch(
        r"(?:那|再|请|帮我|给我|你|现在|\s)*(?:(打开|在|用|启动)?网易云(?:音乐)?[，, ]*)?"
        r"搜(?:索|一搜)?(?:一下)?\s*[：:]?\s*(.{1,200}?)(?:这首歌)?[，, ]*"
        r"(?:(?:并且?|然后|接着|再)?播放(?:一下)?(?:这首歌|它)?)吧?[。！!]*", text)
    if match:
        title = match[2].strip()
        if title[:1] in "《“「\"" and title[-1:] in "》”」\"":
            title = title[1:-1]
        if not title or re.search(r"[，,。；;！？“”「」《》\"\n]|播放|打开|关闭|发送|提醒|顺便|搜索|然后|并且|删除|暂停", title):
            return None
        prefix = match[1] or "在"
        text = f"{prefix}网易云音乐搜索“{title}”并播放"
    elif not explicit or re.search(r"播放|[；;]|然后|并且|顺便|暂停", text):
        return None
    search = desktop_search(text)
    if search and search[0] == player and linked_desktop_task(text):
        return text, {"window": player, "action": "search", "text": search[1]}
    return None
