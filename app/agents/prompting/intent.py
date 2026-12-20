"""用户意图与动作分句；与模型传输协议无关。"""
from __future__ import annotations
import logging
import re
import json
from contextvars import ContextVar
from typing import Optional
from app.core.platform.desktop_apps import app_name

current_action_intent = ContextVar("action_intent", default=None)
current_user_text = ContextVar("user_text", default="")
previous_user_text = ContextVar("previous_user_text", default="")


def intent_middleware():
    from langchain.agents.middleware import wrap_model_call

    @wrap_model_call
    async def select_tools(request, handler):
        from app.core.execution_context import current_project_workspace, PROJECT_PATH_ARGUMENTS
        intent = current_action_intent.get()
        allowed = _INTENT_TOOL_NAMES.get(intent)
        from app.modules.chat.sticker_policy import current_sticker_turn
        turn = current_sticker_turn.get()
        if intent == "recycle":
            request = request.override(tools=[t for t in request.tools if t.name in RECYCLE_TOOLS])
        elif current_project_workspace.get() is not None:
            request = request.override(tools=[t for t in request.tools if t.name in PROJECT_PATH_ARGUMENTS])
        elif allowed:
            names = set(allowed) | set(_ALWAYS_TOOL_NAMES)
            # 操作现有窗口时重复启动程序会产生同名窗口，导致后续确认无法绑定唯一目标。
            text = current_user_text.get()
            search = desktop_search(text)
            if intent == "desktop" and (search
                    or re.search(r"已(?:经)?打开|打开.{0,12}了[，。啊,]", text)
                    or not re.search(r"打开|启动|拉起|调出|运行|新建|开一下|开个|点开", text)):
                names.discard("open_app")
            if intent == "desktop" and search and search[0] == "网易云音乐" and linked_desktop_task(text):
                names = {"desktop_control"}
            if turn is not None and turn.allowed and not turn.sent:
                names.add("send_sticker")
            request = request.override(tools=[t for t in request.tools if t.name in names])
        if turn is not None:
            if not turn.allowed or turn.sent:
                request = request.override(tools=[t for t in request.tools if t.name != "send_sticker"])
        if intent in ("desktop", "mouse_click", "web_search"):
            log.info("本轮工具筛选：类别=%s，数量=%d，桌面操作可见=%s", intent, len(request.tools),
                     any(t.name == "desktop_control" for t in request.tools))
        return await handler(request)
    return select_tools

log = logging.getLogger(__name__)


_SEARCH_COMMAND = re.compile(
    r"(?:^|打开|启动|使用|在|用|点开)\s*(?:(?:我?电脑|桌面)(?:上)?的?)?\s*"
    r"((?:microsoft\s*)?edge|(?:google\s*)?chrome|谷歌浏览器|网易云(?:音乐)?|cloudmusic)(?![a-z0-9_])", re.I)
_SEARCH_VERB = re.compile(r"搜索(?!框|栏|引擎)(?:一下)?|搜一下|搜一搜|查一下")
_QUOTED = re.compile(r"""“([^”]*)”|"([^"]*)"|「([^」]*)」|‘([^’]*)’|'([^']*)'""")


RECYCLE_TOOLS = ("list_desktop_files", "search_files", "recycle_file")
_FILE_TARGET = re.compile(r"文件(?!传输助手)|文档|桌面上|回收站|[A-Za-z]:[\\/]|[.][a-zA-Z0-9]{1,8}(?![a-zA-Z0-9])", re.I)
_REMOVE = re.compile(r"删(?:除|掉|了|一下|去)?|移除|(?:放|移|扔|丢)(?:到|进|入)回收站|回收文件")


def removal_request(text: str) -> bool:
    """只有本轮明确要求删除文件才提供回收入口。引用内容本身不能触发。"""
    if not isinstance(text, str) or not text:
        return False
    command = _QUOTED.sub("□", text)
    return bool(_REMOVE.search(command) and _FILE_TARGET.search(text)
                and not _NEGATION_RE.search(command)
                and not re.search(r"怎么|如何|为什么|能否|教程|提醒我|记住|已经|上次|刚才删|撤销|恢复|还原"
                                  r"|删(?:除|掉)?(?:这个|那个|一条)?(?:提醒|闹钟|邮件|消息|记录|最后一位)", command))


_MUSIC_END = re.compile(
    r"(?:这首歌)?\s*(?:[，,]\s*|(?=并|然后|接着|再))"
    r"(?:并且?|然后|接着|再)?\s*(?:帮我|直接)?(?P<no>不要|别|不用|不)?播放(?:一下)?(?:这首歌|它)?[。！!]*\s*$")


def _search_request(text):
    command = _QUOTED.sub("□", text)
    matches = list(_SEARCH_COMMAND.finditer(command))
    if len(matches) != 1:
        return None
    match = matches[0]
    app = app_name(match[1])
    options = None
    if app == "网易云音乐":
        from app.infra.desktop_plan import MusicOptions
        # 只有引号外、紧跟单一歌名的明确指令才允许播放。模型参数不能开启启动和播放。
        text = re.sub(r"《([^《》“”]+)》", r"“\1”", text) if "□" not in command else text
        command = _QUOTED.sub("□", text)
        end = _MUSIC_END.search(command, match.end())
        play = bool(end and not end["no"])
        if end:
            command = command[:end.start()]
            if play and ("□" in command and not command.rstrip().endswith("□")
                         or re.search(r"只搜|只查|不播放|是否|能否|可否|如果", command)):
                play = False
        launch = bool(match[0].lstrip().startswith(("打开", "启动", "点开"))
                      and not re.search(r"已(?:经)?$|刚刚?$", command[:match.start()])
                      and not re.match(r"\s*了", command[match.end():]))
        options = MusicOptions(launch=launch, play=play)
    query = _search_query(text, command, match)
    if not app or not query or query in ("吗", "吗？", "吗?", "呢", "呢？", "什么", "一下"):
        return None
    return app, query, options


def music_window_action(text):
    """只认单独的明确命令，不从引语、否定句或模型参数推断关窗。"""
    command = re.sub(r"^(?:请|麻烦|那|帮我|给我|你|现在|把|再|\s)*", "", text).strip(" 。！!吧啊")
    app = r"网易云(?:音乐)?"
    if re.fullmatch(rf"(?:关(?:闭|掉)?(?:一下)?{app}(?:这个应用|客户端|主窗口|窗口)?|{app}(?:这个应用|主窗口)?关(?:闭|掉))", command):
        return "close_music"
    if re.fullmatch(rf"(?:暂停(?:一下)?{app}(?:的?播放)?|{app}(?:的?播放)?暂停(?:一下)?(?:播放)?)", command):
        return "pause_music"
    return None


def desktop_search(text: str) -> tuple[str, str] | None:
    request = _search_request(text)
    return request[:2] if request else None


def music_options(text):
    request = _search_request(text)
    return request[2] if request else None


def matches_search(step, text):
    return desktop_search(text) == (app_name(step["window"]), step["text"])


def edge_search_query(text: str) -> str | None:
    search = desktop_search(text)
    return search[1] if search and search[0] == "Edge" else None


def _search_query(text, command, match):
    """只接受明确要求提交的单个搜索词，保留引号内的标点。"""
    if (_NEGATION_RE.search(command)
            or re.search(r"只(?:需|要)?(?:填|输入)|不.{0,5}(?:搜|提交|回车|查一下)", command)):
        return None
    tail = command[match.end():]
    verb = _SEARCH_VERB.search(tail)
    if not verb or re.search(r"怎么|如何|为什么|提醒|记住|刚才|刚刚|已经(?!打开)|昨天|哔哩哔哩|B站|抖音|百度|谷歌搜索",
                             command[:match.end()+verb.start()], re.I):
        return None
    quoted = list(_QUOTED.finditer(text))
    if quoted:
        if len(quoted) != 1 or not (re.match(r"\s*[：:]?\s*□", tail[verb.end():])
                or re.search(r"(?:输入|填入|键入)\s*[：:]?\s*□\s*[，,]?\s*(?:进行|并|然后|再)?$", tail[:verb.start()])):
            return None
        return quoted[0].group(quoted[0].lastindex) or None
    query = tail[verb.end():].lstrip(" ：:")
    if re.search(r"[，,；;]\s*(?:然后|接着|再|并|顺便|帮我|记住|发送|删除|打开|提醒)", query):
        return None
    if not query:
        typed = re.search(r"(?:输入(?!框)|填入|键入)\s*(.+?)(?:进行|并|然后|再)?$", tail[:verb.start()])
        query = typed[1].strip(" ，,") if typed else ""
    return query or None


_CALC_TASK = re.compile(
    r"(?:计算器|计数器|calculator).{0,24}?(?:退格|删(?:掉|除|去)?(?:最后|末尾|一位|[。！!？?]?$)|backspace)"
    r"|"
    r"(?:计算器|计数器|calculator).{0,24}?\d+\s*(?:加|[+＋])\s*\d+"
    r"|(?:点击|点一下|按下)(?:屏幕|鼠标).{0,8}(?:计算|算一下)"
    r"|(?:点击|操作|按一下)(?:计算器|计数器|calculator)(?:啊|吧|呀|[。！!]?$)", re.I)


def calculator_task(text):
    return bool(_CALC_TASK.search(text))


def linked_desktop_task(text):
    # “打开计算器，并且计算…”和“打开 Edge，在输入框输入…进行搜索”都只需桌面工具链。
    return bool(desktop_search(text) or calculator_task(text)) and not re.search(
        r"提醒|邮件|微信|发给|翻译|下载|另[外一]|顺便|记住|天气|发送|关闭|锁屏|新建|设置|生成", _QUOTED.sub("", text))


def ambiguous_voice_action(text):
    """只拦截语音里可见的指令缺损、冲突或同音误识别，不自动猜测更正后的操作。"""
    command = _QUOTED.sub("□", text.strip())
    if not re.search(r"打开|打開|搜|射鎖|射锁|查找|点击|點擊|删除|刪除|发送|發送|回收", command):
        return False
    if (re.search(r"流浪器|浏览气|瀏覽氣|射[鎖锁]|搜[鎖锁]|打[開开]得盈|听不清|聽不清|�|\[噪音\]", command)
            or re.search(r"(?:搜索|打开|发送|删除).{0,24}(?:不对|说错了|算了|別了|取消)[。！!]*$", command)):
        return True
    return not desktop_search(text) and bool(re.fullmatch(
        r"(?:请|麻烦|帮我|你|给我|现在|再|\s)*(?:打开|打開|搜索?|查找|点击|删除|发送)(?:一下)?[啊吧呢吗嗎。！？?!\s]*", command))

_CHAT_ACTION = re.compile(
    r"(?:微信|WeChat|文件传输助手|QQ)[^，。！？\n]{0,24}"
    r"(?:发(?:送|给|一|条|个|消息|微信|文字|[：:])|草稿|自我介绍|回复|切换到|打开会话|打个招呼)"
    r"|给[^，。！？\n]{1,16}发(?:送)?(?:一?条|个)?(?:微信|WeChat)"
    r"|(?:回复|发给)[^，。！？\n]{1,16}的(?:微信|WeChat)"
    r"|(?:发送?|回复|草拟|发给|切换到|找到|打开|点开)[^，。！？\n]{0,20}(?:文件传输助手|微信消息|微信草稿)", re.I)

_INTENT_TOOL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    # 提醒类（多种常见说法）—— 放在最前，避免被 open_app 的「开」误匹配
    ("add_reminder", re.compile(
        r"(?:(?:帮?我)?(?:设置|设个|设一下|加个|定个|定)?(?:提醒|闹钟)|"
        r"提醒我|叫我|到点叫我|"
        r"\d+\s*(?:分钟|秒钟|秒|小时|天|个钟头?)\s*(?:之后?|后)\s*提醒|"
        r"(?:之后?|(?<!最)后)\s*(?:提醒|叫我|告诉我))"
        r"[^.。!！?？\n]*",
        re.UNICODE)),
    # 备用：纯「XX 分钟后」类
    ("add_reminder", re.compile(
        r"\d+\s*(?:分钟|秒钟|秒|小时|天|个钟头?)\s*(?:之后?|后)\s*"
        r"(?:提醒|叫我|告诉我)",
        re.UNICODE)),
    # 「10 秒后叫我」「5 分钟后告诉我要」
    ("add_reminder", re.compile(
        r"\d+\s*(?:分钟|秒钟|秒|小时|天|个钟头?)"
        r"\s*(?:之后?|后)\s*(?:叫我|告诉我|喊我)",
        re.UNICODE)),
    # 记住类（也在 open_app 前，避免「记住 QQ」之类被误判）
    ("remember_fact", re.compile(
        r"(?:请|帮我)?(?:记住|记一下|别忘了|记着|记下)"
        r"(?:[：:，,。\s]*)"
        r"([\u4e00-\u9fffA-Za-z0-9].{1,80})",
        re.UNICODE)),
    ("mail", re.compile(
        r"(?:回复|回一下|回封|查找?|找一下|搜索|看看|看一下|写|发送?|寄).{0,32}?(?:邮件|来信|电邮|邮箱|收件箱|e-?mail|[\w.+-]+@[\w.-]+)"
        r"|(?:邮件|来信|电邮|收件箱).{0,16}?(?:回复|发送|发给|查找|搜索)", re.I)),
    # 明确要上网找教程、软件时，不能把搜索词当作本机操作。
    ("web_search", re.compile(
        r"(?:联网搜|上网搜|网上搜|搜索|搜一下|查一下|找一下)[^，。！？\n]{0,32}(?:教程|攻略|插件|软件|用法)")),
    ("desktop", _SEARCH_COMMAND),
    ("web_search", re.compile(r"(?:浏览器|网页).{0,10}(?:抖音|哔哩哔哩|B站).{0,14}搜", re.I)),
    ("desktop", _CHAT_ACTION),
    ("desktop", _CALC_TASK),
    # 桌面控件操作优先于联网搜索的「找一下」「内容」「消息」等泛词。
    ("desktop", re.compile(
        r"desktop_control|识屏|识别.{0,15}(?:屏幕|窗口|界面|按钮|输入框)|跨(?:应用|窗口)"
        r"|(?:图标|视觉模型).{0,10}(?:位置|定位)|(?:识别|定位|查找|找到).{0,14}图标"
        r"|(?:操控|操作|控制)(?:一下)?(?:电脑|桌面|屏幕|鼠标)"
        r"|(?:寻找|找(?:到|一下)?|点击|点一下|点开|按下|查看|看看|看一?下).{0,24}(?:按钮|选项卡|菜单项|输入框|搜索框)"
        r"|(?:查看|看看|看一?下|读取).{0,16}(?:窗口|界面|聊天框|屏幕)(?:上|里|中|内|的|有|显示|[，,。？！?!]|$)"
        r"|(?:查看|看看|看一?下|找一?下).{0,20}(?:输入(?:文字|文本)?的?区域|编辑区)"
        r"|(?:找到|点击|点一下|按下).{0,10}(?:计算器|Calculator)(?:上|里|中)?的?(?:数字|按键|键|[0-9])"
        r"|(?:计算器|Calculator)(?:上|里|中)?\s*(?:点击|点一下|按下)\s*(?:数字)?\s*[0-9]"
        r"|(?<!不)(?:用|在)\s*(?:Windows\s*)?(?:标准)?(?:计算器|Calculator)(?:上|里|中)?\s*(?:计算|算)(?:一下|下)?\s*[0-9]"
        r"|(?:窗口|界面|应用).{0,28}(?:点击|点一下|查找|寻找|输入|填写|切换)"
        r"|在(?:微信|QQ|WeChat|[^，。！？,\n]{1,12}(?:里|中|上))\s*(?:输入(?!法)|填入|键入|打几个字|打字)"
        r"|(?:输入框|搜索框|编辑框|聊天框)(?:中|里|内|上)?\s*(?:输入|填写|填入|写入|键入|粘贴|打字)"
        r"|(?:输入到|填到|填入|写入|写进|粘贴到).{0,16}(?:输入框|搜索框|编辑框|聊天框)"
        r"|(?:自动)?(?:点击|点一下)[“「『]|切换到.{1,20}(?:窗口|应用)", re.I)),
    ("mouse_click", re.compile(
        r"(?:连点|连续点击|连续点|自动点击|鼠标(?:左键)?(?:单击|点击|双击)|(?:点击|单击|双击)(?:屏幕|鼠标|当前位置|这里|\s*\d+\s*次))")),
    # 中文动作：打开 / 启动 / 拉起 / 调出 / 运行 / 打开 XX 吧
    # 「开」单独使用时必须后接空白 / 引号 / 数字 / 字母，避免「开会」误匹配
    ("open_app", re.compile(
        r"(?:帮我|请)?(?:打开|启动|拉起|调出|运行|调用|跑)"
        r"\s*[\"「『]?([^\s\"」』。,，.!！?？]{1,30})",
        re.UNICODE)),
    # 单独的「开」+ 空格 / 引号 / 数字 等明确动作语境
    ("open_app", re.compile(
        r"(?:帮我|请)?开\s+[\"「『]?([^\s\"」』。,，.!！?？]{1,30})",
        re.UNICODE)),
    # 查询类（计算/时间/状态/单位换算/农历/截图/系统信息）
    # 「今天」必须后接 (几号|周几|星期几|几)，避免「今天心情不错」误匹配
    ("query", re.compile(
        r"(?:(?:现在)?几[点号]了?|今天(?:几号|周几|星期几)|现在时间|"
        r"你(?:怎么?样|状态如何|心情如何|饿不饿))",
        re.UNICODE)),
    # 备用：屏幕/系统类查询
    ("query", re.compile(
        r"(?:(?:电脑|机器|系统|内存|CPU|处理器)\s*(?:配置|信息|占用|多少|咋样|如何)?|"
        r"看下?(?:下)?(?:桌面|屏幕)|截(?:一张|个)?图|"
        r"查(?:一下)?\s*(?:cpu|内存|CPU|占用|天气|温度)|"
        r"(?:帮我)?(?:查|看看|了解)(?:一下)?\s*(?:系统|电脑|机器|配置|状态))",
        re.UNICODE)),
    # 天气查询意图，容忍「查…天气」中间夹城市名
    ("get_weather", re.compile(
        r"(?:天气|气温|温度|降雨|降水概率|冷不冷|热不热|要不要带伞|该带伞)"
        r"|查(?:一下|一查|查)?\s*[^，。！？\n]{0,8}?(?:天气|气温|温度)"
        r"|[^，。！？\n]{0,8}?天气(?:怎么样|如何|如何呀|咋样|好吗)",
        re.UNICODE)),
    # ActivityWatch 活动查询意图：触发 force_tool_use 让国产模型乖乖发出 tool_calls
    # 触发关键词：刚才/最近/过去/在干嘛/在做什么/看了什么/用过什么/
    #             当前窗口/焦点窗口/打开什么/哪些网站
    ("aw_query", re.compile(
        r"(?:"
        # 「我刚才在干嘛/做什么/看了什么/用了什么」
        #    / 「过去一小时看了什么」(中文时间词 + 动词)
        r"(?:我|主人)?(?:刚才|刚刚|之前|最近|过去)"
        r"(?:(?:一?[半个]?|(?:[两三四五六七八九零一1-9]|\d+)\s*)?\s*(?:分钟|秒钟|秒|min|小时|h|个?钟头))?"
        r"(?:在|都|)?"
        r"(?:干(?:嘛|什么|了些啥|了啥)|做(?:什么了|些啥|了啥)|看了?什么|用了?什么|看过?什么|浏览过?什么)"
        r"|"
        # 「我现在用哪个窗口/当前打开什么应用」
        r"(?:我|主人)?(?:当前|此刻|现在|正?在)"
        r"(?:用|开|看|浏览|焦点)?(?:哪个|什么|哪儿|啥)"
        r"(?:窗口|应用|程序|网站|标签|页面|网页)"
        r"|"
        # 「最近看了哪些网站」
        r"(?:我|主人)?(?:最近|刚才|刚刚|过去)"
        r"(?:逛了?|看了?|打开了?|上过?|用过?)?\s*(?:哪些|什么|哪)(?:网站|网页|标签|应用)"
        r"|"
        # 「aw 状态 / 工具在不在」
        r"aw\s*(?:状态|工具|在不在|有没有)"
        r"|"
        # 「ActivityWatch / 活动感知 在吗」
        r"(?:activity\s*watch|活动感知)\s*(?:在吗|开了吗|状态|怎么用)"
        r")",
        re.UNICODE | re.IGNORECASE)),
    # 搜索类（实时信息/时效性内容/未知答案）—— web_search 工具
    # 触发 force_tool_use 的关键词：
    # - 时效性词（最新一集/最近一期等）
    # - 求知欲（搜一下/搜索/查查 + XX 是什么）
    # - 内容查询（讲了什么/说了什么/演了什么）
    # - 事实核查（XX 是不是 / XX 真的吗）
    ("web_search", re.compile(
        r"(?:最新[一]?(?:集|期|话|话集|章节|章|话剧情|消息|动态|进展|进展如何)|"
        r"最近[一]?(?:集|期|话|章|更新|发布)|"
        r"(?:(?:帮?我)?(?:搜|搜索|查查|查一下|查一查|找下?|找一下|搜一下|搜一搜|搜搜))"
        r"[^.。!！?？\n]{0,40}|"
        r"(?:讲(?:了|的)?什么|演(?:了|的)?什么|说(?:了|的)?什么|内容|剧情|进展|消息|"
        r"新(?:闻|动态)|官方(?:说|发[布布]?))"
        r"[^.。!！?？\n]{0,40}|"
        r"(?:现在|当前|今年|最近)\s*(?:.{1,20}?)\s*(?:怎么样|如何|怎样|什么|几号|多少))",
        re.UNICODE)),
)

# 只匹配没有新宾语的短追问。「在仔细找一下」是「再仔细找一下」的常见输入误差。
_RECHECK = re.compile(
    r"(?:请|麻烦)?(?:你)?(?:帮我)?(?:再|在)?(?:仔细|认真)?(?:再)?"
    r"(?:找找|找一?下|看看|看一?下|查查|查一?下|检查一下|确认一下)"
    r"(?:那个工具|这个工具|工具列表)?(?:吧|呢|呀|啊)?[。？！!?]*"
)


def detect_action_intent(text: str, *, previous: str = "") -> Optional[str]:
    """轻量判定用户消息是否需要工具调用。

    返回：
        - None：自由文本（闲聊/情绪/否定），不强制调工具
        - str：命中的工具类别（"open_app"/"add_reminder"/"remember_fact"/
              "query"/"get_weather"/"web_search"），
              代表「这一轮必须调工具，否则就是幻觉」
    """
    if not text:
        return None
    text = text.strip()
    if removal_request(text):
        return "recycle"
    if music_window_action(text):
        return "desktop"
    if previous and (_RECHECK.fullmatch(text) or re.fullmatch(
            r"(?:你|我)?(?:已经|刚刚)?(?:打开|恢复)(?:了)?(?:窗口|程序|应用)了?[啊呀吧。！!]*|(?:你)?(?:重新|再)试一?下[。！!]*", text)):
        # 只沿用可见的工具类别。上一轮的步骤和确认都不能带到本轮。
        prior = detect_action_intent(previous)
        if prior in ("desktop", "mouse_click"):
            return prior
    for intent, pat in _INTENT_TOOL_PATTERNS:
        m = pat.search(text)
        if not m:
            continue
        if pat is _SEARCH_COMMAND and not desktop_search(text):
            continue
        if pat is _CHAT_ACTION:
            # 否定或复述发送经历时不要再让「消息」命中联网搜索。
            clause = re.split(r"[，。！？\n]", text[:m.end()])[-1]
            if (_NEGATION_RE.search(clause) or re.search(r"(?:刚才|刚刚|已经|昨天)给", clause)
                    or re.match(r"(?:失败|不了|不出去|怎么|为什么|了[。！？]?$)", text[m.end():])):
                return None
        # 否定要认：触发词前面带否定词的一律不算（主人说「别做」桌宠不能做完还报喜）
        if _NEGATION_RE.search(text[max(0, m.start() - 8):m.start()]):
            log.debug("detect_action_intent: %s 命中但前面有否定，跳过", intent)
            continue
        return intent
    return None

_NEGATION_RE = re.compile(r"(?:不要|别|不用|不需要|不想|不能|不许|无需|没必要|禁止|甭|勿|取消)")

def request_action_parts(text: str) -> list[str]:
    """Return the explicit action clauses used by completion tracking."""
    if removal_request(text):
        return [text.strip()]
    parts = re.split(r"[，,；;]|\s*(?:然后|接着|再帮|并且|并|同时|顺便|另外|以及|还有)\s*",
                     (text or "").strip())
    return [p.strip() for p in parts if p.strip() and _ACTION_VERB_RE.search(p)]

def count_request_actions(text: str) -> int:
    """数出主人这句话里并列了几件要做的事（0 / 1 / 2 / 3+）。

    用纯语言分句计数，不碰工具注册表（意图名不等于实际工具名，按名字比会误判）。
    调用方拿它跟「实际执行了几个不同工具」比大小，判断是不是只做了一半。

        「查一下广州天气，提醒我明天带伞」   → 2
        「帮我搜一下十月新番，并打开B站」     → 2
        「打开QQ」                            → 1
        「今天天气怎么样」                    → 0（没有动作动词）
    """
    return len(request_action_parts(text))

_ACTION_VERB_RE = re.compile(
    r"(?:查|搜|搜一|寻找|找一|打开|启动|运行|拉起|设置|设个|设一下|定个|定一个|加个|添加|"
    r"记住|记一下|记下|提醒|叫我|到点|翻译|算一下|计算|下载|发送|发一下|安排|"
    r"看看|看一下|看一下|列出|帮我查|帮我想|生成|写一个|新建|删除|关闭|锁屏)"
)


_ALWAYS_TOOL_NAMES: tuple[str, ...] = (
    "remember_fact", "recall_memory", "forget_memory",
)

_INTENT_TOOL_NAMES: dict[str, tuple[str, ...]] = {
    "recycle": RECYCLE_TOOLS,
    "mail": ("lookup_email", "search_mail", "send_email", "get_current_time", "date_info"),
    "desktop": ("desktop_control", "open_app", "list_installed_apps"),
    "mouse_click": ("click_mouse", "calculate", "convert_units", "desktop_control"),
    "open_app": (
        "open_app", "list_installed_apps", "open_website", "desktop_control",
        "open_file_explorer", "open_terminal", "open_notepad",
        "list_desktop_files", "read_text_file", "get_current_time",
        "get_weather",
    ),
    "add_reminder": (
        "add_reminder", "list_reminders", "delete_reminder",
        "get_current_time", "date_info", "get_weather", "say_to_user",
    ),
    "remember_fact": (
        "remember_fact", "recall_memory", "forget_memory",
        "get_current_time", "get_pet_status", "date_info",
    ),
    "query": (
        "get_current_time", "get_pet_status", "system_info", "get_battery",
        "get_volume", "get_brightness", "calculate", "convert_units",
        "date_info", "take_screenshot_tool", "get_clipboard", "desktop_control",
        "list_installed_apps", "list_processes", "get_tts_mute_status",
        "get_weather",
    ),
    "get_weather": (
        "get_weather", "get_current_time", "date_info", "say_to_user",
        "web_search",
    ),
    "web_search": (
        "web_search", "fetch_url_text", "open_website", "ocr_image",
        "read_text_file", "get_current_time", "list_installed_apps",
        "get_weather",
    ),
    "aw_query": (
        "mcp_aw_aw_status",
        "mcp_aw_aw_get_recent_activities",
        "mcp_aw_aw_get_current_window",
        "mcp_aw_aw_get_browser_tabs",
    ),
}

_INTENT_BLOCKED_TOOLS: dict[str, dict[str, str]] = {
    "add_reminder": {
        "countdown": ("错误：本轮不提供 countdown。主人要的是「闹钟/提醒」，"
                      "请改用 add_reminder —— 它会存进 reminders.json，"
                      "重启后还在，也能取消。countdown 只活在内存里，一关就没。"),
        "list_countdowns": "错误：本轮不提供倒计时相关工具，请改用 list_reminders。",
        "cancel_countdown": "错误：本轮不提供倒计时相关工具，请改用 list_reminders / delete_reminder。",
    },
}

def _pending_actions(text: str, executed_tools: list) -> list[str]:
    """Match explicit goals to distinct successful calls; retries do not add goals.

    Literal arguments disambiguate repeated tools (open A/open B). A unique
    intent match also covers parameterless queries and unique normalized targets.
    Ambiguous goals stay pending for one explicit clarification to the model.
    """
    goals = request_action_parts(text)
    calls = {}
    for name, raw_args, env in executed_tools:
        if env.get("status") != "ok":
            continue
        try:
            args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
            key = (name, json.dumps(args, sort_keys=True, ensure_ascii=False))
        except (ValueError, TypeError):
            continue
        calls[key] = args
    remaining = set(range(len(goals)))
    available = set(calls)

    def normalize(value):
        return re.sub(r"[\W_]+", "", str(value).casefold())

    def compatible(index, key):
        intent = detect_action_intent(goals[index])
        return not intent or key[0] in _INTENT_TOOL_NAMES.get(intent, ())

    def primary(index, key):
        intent = detect_action_intent(goals[index])
        names = {"mouse_click": ("click_mouse",), "desktop": ("desktop_control",), "mail": ("send_email",),
                 "open_app": ("open_app", "open_website", "open_notepad",
                               "open_terminal", "open_file_explorer"),
                 "web_search": ("web_search",), "get_weather": ("get_weather",),
                 "add_reminder": ("add_reminder",), "remember_fact": ("remember_fact",)}
        return key[0] in names.get(intent, _INTENT_TOOL_NAMES.get(intent, ()))

    for index, goal in enumerate(goals):
        normalized = normalize(goal)
        for key in sorted(available):
            args = calls[key]
            values = args.values() if isinstance(args, dict) else ()
            targets = [normalize(v) for v in values if isinstance(v, str) and v.strip()]
            if compatible(index, key) and any(v and v in normalized for v in targets):
                remaining.discard(index)
                available.remove(key)
                break
    # Only accept a nonliteral match when there is one possible goal/call pair.
    for index in sorted(remaining):
        choices = [key for key in available if compatible(index, key)
                   and (not any(isinstance(value, str) and value.strip()
                                for value in (calls[key] or {}).values())
                        or (primary(index, key) and
                            sum(primary(other, key) for other in range(len(goals))) == 1))]
        if len(choices) > 1:
            # 同一意图下多个工具都兼容时，认「这个意图的正主工具」——
            # 否则 web_search 的意图列表里也有 open_website，
            # 两件都做完的事会被判成歧义，白白多刷一轮。
            primaries = [key for key in choices if primary(index, key)]
            if len(primaries) == 1:
                choices = primaries
        if len(choices) == 1:
            key = choices[0]
            if sum(compatible(other, key) for other in remaining) == 1:
                remaining.remove(index)
                available.remove(key)
    return [goal for index, goal in enumerate(goals) if index in remaining]
