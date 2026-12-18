"""聊天消息、媒体气泡及富文本渲染。"""
from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Optional
from app.core.qt.qt_compat import QApplication, QTextCursor, QTimer
from app.agents.runtime.compaction import SUMMARY_MARKER
from app.modules.chat.stickers import STICKER_TOOL_NAME, resolve_sticker_artifact, sticker_data_url
from .message import Message
from .utils import (_VOICE_KIND, _format_time_short, _html_escape, _img_open_key,
                    _tool_status, _unpack_tool, _voice_play_key, resolve_voice_artifact,
                    voice_bar_count, voice_play_icon_data_url, voice_waveform_bars,
                    voice_waveform_data_url)

log = logging.getLogger(__name__)


def _mood_color(token: str) -> str:
    """桌宠心情色按当前主题取（色值只认 app/core/qt/ui_theme.py 的令牌表）。"""
    from app.core.qt.ui_theme import current_token

    return current_token(token, QApplication.instance())


_UI_TOOL_DONE_TEXT = "好的，已经帮主人搞定啦~"

_UI_TOOL_DONE_FAIL_TEXT = (
    "唔…刚才那一步没能成功，主人看看上面的操作记录，"
    "要的话我再试一次~"
)



class MessageRendering:
    def _voice_bubbles_html(self, tools: list, msg_ts: float = 0.0) -> str:
        """语音条：一次语音一条独立消息（时长 / 文件名 / 再听一遍）。

        语音是**听得见的消息**，不能只缩在「已执行操作」里面 ——
        主人要一眼看到「念了多久、音频在哪、能不能再听一遍」。
        解析不出产物就**不出声**（退化成普通工具行），不编路径。
        """
        if not tools:
            return ""
        rows = []
        for t in tools:
            name, args, result, status = _unpack_tool(t)
            if name not in _VOICE_KIND:
                continue
            # 只有真成了才出语音条（失败的那步在工具块里已经标红）
            if _tool_status(result, status) != "ok":
                continue
            art = resolve_voice_artifact(name, args, result, at=msg_ts)
            if not art:
                continue
            rows.append(self._voice_bubble_html(art))
        return "".join(rows)

    def _voice_bubble_html(self, art: dict) -> str:
        """一条语音条（voice bubble）的 HTML —— **QQ 语音消息**那样子。

        一个播放按钮 + 一排波形 + 时长，就这一行。

        **没有文件名**，也没有「11.8 秒 + 文件名」那一坨
        （owner 原话：「不要显示『11.8 秒 sing_20261030-200825.wav』这种东西」）。

        波形怎么来的（**不说假话**）：
          · 文件还在、而且是能读的 wav → 按采样算的**真包络**（每段的 RMS）；
          · 读不出来（文件没了 / 不是 wav）→ 由「路径 + 时长」算的
            **装饰性图案**，只是「像波形」，不代表音频里的真实起伏。

        播放入口用**页内锚点**（#vp-KEY），不用自定义 scheme：
        QTextBrowser 点自定义 scheme 的链接会把它当成「新文档地址」重载，
        整份聊天区会被清空（空白）—— 详见 _on_chat_anchor_clicked。
        """
        dur = float(art.get("duration") or 0.0)
        dur_txt = ("%.1f 秒" % dur) if dur > 0 else "时长未知"
        path = str(art.get("path") or "")
        bars = voice_waveform_bars(path, dur, buckets=voice_bar_count(dur))
        wave_html = ('<img class="voice-wave voice-bar" src="%s" width="%d" height="24"/>'
                     % (voice_waveform_data_url(bars, _mood_color("chat-text-quiet")), len(bars) * 5))
        if art.get("exists"):
            key = _voice_play_key(path)
            self._voice_play_map[key] = path
            self._voice_dur_map[path] = dur
            play = (
                '<a href="#vp-%s" class="voice-btn" title="播放这条语音">'
                '<img class="voice-ico" src="%s" width="14" height="14" alt=""/>'
                '</a>' % (key, voice_play_icon_data_url())
            )
            cls = "voice-bubble vkey-%s" % key
        else:
            play = '<span class="voice-missing">音频文件已不在</span>'
            cls = "voice-bubble voice-missing"
        return (
            '<table class="%s" cellspacing="0" cellpadding="6" '
            'style="background:%s;border:1px solid %s;margin:4px 0 8px 0;"><tr>'
            '<td valign="middle" style="border:0;">%s</td>'
            '<td valign="middle" style="border:0;">%s</td>'
            '<td valign="middle" style="border:0;color:%s;font-size:9pt;">%s</td>'
            '</tr></table>'
        ) % (cls, _mood_color("chat-bg-voice"), _mood_color("chat-border-voice"),
             play, wave_html, _mood_color("chat-text-quiet"), dur_txt)

    # ------------------------------------------------------------------
    # 表情包（send_sticker）
    #
    # 表情包是**一条消息**，跟语音条一个级别：结果一到就画成独立气泡，
    # **不等这一轮说完**（等了主人就看不到"桌宠现在什么心情"）。
    # ------------------------------------------------------------------

    def _sticker_bubbles_html(self, tools: list) -> str:
        """消息里的表情包气泡（历史回放走这条路）。

        已经**单独画过**的（这一轮里 send_sticker 的结果一到就画了）
        跳过 —— 同一张表情不画两遍。
        """
        if not tools:
            return ""
        rows = []
        for t in tools:
            name, args, result, status = _unpack_tool(t)
            if name != STICKER_TOOL_NAME:
                continue
            # 只有真成了才出表情包（失败的那步在工具块里已经标红）
            if _tool_status(result, status) != "ok":
                continue
            if (name, args, result) in getattr(self, "_sticker_shown", set()):
                continue
            art = resolve_sticker_artifact(name, args, result)
            if not art or not art.get("exists"):
                continue
            html = self._sticker_bubble_html(art)
            if html:
                rows.append(html)
        return "".join(rows)

    def _sticker_bubble_html(self, art: dict) -> str:
        """一张表情包的气泡 HTML —— 图片 + 名字，点图看大图。

        图读不出来就返回空串，避免显示坏图。
        """
        path = str(art.get("path") or "")
        if art.get("kind") == "animated":
            from app.ui.widgets.chat_images import ChatAnimations
            if not hasattr(self, "_chat_animations"):
                self._chat_animations = ChatAnimations(self.chat_view)
            url = self._chat_animations.register(path)
        else:
            url = sticker_data_url(path)
        if not url:
            return ""
        label = _html_escape(str(art.get("label") or "表情包"))
        # 点开看大图：跟聊天里的普通图片走同一套 img-open 锚点
        key = _img_open_key(path)
        self._img_open_map[key] = Path(path).resolve().as_uri()
        return (
            '<table class="sticker-bubble" width="176" cellspacing="0" cellpadding="6"><tr><td align="center">'
            '<p style="margin:0;line-height:100%%;"><a href="#img-%s" title="点击看大图">'
            '<img class="sticker-img" src="%s" alt="%s" width="160" height="160"/>'
            '</a></p>'
            '<p class="sticker-cap" style="margin:2px 0;line-height:100%%;">%s</p>'
            '</td></tr></table>'
        ) % (key, url, label, label)

    def _handle_sticker_tool(self, name: str, args: str, result: str,
                             status: str = "") -> None:
        """send_sticker 的结果到了 → **立刻**画一个表情包气泡。

        这一步**不能**被"没有当前气泡"挡住 —— 表情包是界面自己的事。
        """
        if name != STICKER_TOOL_NAME:
            return
        try:
            if _tool_status(result, status) != "ok":
                return
            art = resolve_sticker_artifact(name, args, result)
            # 文件没了 / 解析不出来 → 不画气泡（工具块里已经如实标红）
            if not art or not art.get("exists"):
                log.info("表情包产物不可用，跳过气泡：%s", art)
                return
            html = self._sticker_bubble_html(art)
            if not html:
                return
            self._sticker_shown.add((name, args, result))
            self._sticker_arrived.append(art)
            self._insert_sticker_bubble(html)
        except Exception:  # noqa: BLE001
            log.exception("表情包气泡渲染失败")

    def _insert_sticker_bubble(self, html: str) -> None:
        """把表情包气泡插进聊天区。

        插在**流式占位气泡前面**（而不是追加到末尾）：占位气泡每次刷新都会
        把"锚点 -> 末尾"整段删掉重画（_refresh_streaming_message），追加在
        末尾的表情包会被一起擦掉。插在锚点前面、再把锚点往后挪，就不会被擦。
        """
        try:
            cursor = self.chat_view.textCursor()
            anchor = getattr(self, "_streaming_anchor_pos", None)
            if anchor is None:
                cursor.movePosition(QTextCursor.MoveOperation.End)
                cursor.insertHtml(html)
                cursor.insertBlock()
            else:
                cursor.setPosition(anchor)
                start = cursor.position()
                cursor.insertHtml(html)
                cursor.insertBlock()
                # 占位气泡被往后挪了这么远 → 锚点跟着挪
                self._streaming_anchor_pos = start + (cursor.position() - start)
            sb = self.chat_view.verticalScrollBar()
            sb.setValue(sb.maximum())
        except Exception:  # noqa: BLE001
            log.exception("插入表情包气泡失败")

    def _project_progress_html(self, progress: list[str]) -> str:
        if not progress:
            return ""
        from app.core.qt.ui_theme import current_token
        app = QApplication.instance()
        text = current_token("text", app)
        background = current_token("bg", app)
        accent = current_token("accent", app)
        # QTextBrowser 不支持浏览器的 details 折叠；普通富文本保证计划始终可读。
        rows = "<br/>".join(_html_escape(line).replace("\n", "<br/>") for line in progress)
        return (f'<div class="project-progress" style="color:{text};background-color:{background};'
                f'padding:8px;margin:4px 0;"><b style="color:{accent};">项目计划与进度</b>'
                f'<br/>{rows}</div>')

    def _thoughts_html(self, thoughts: list) -> str:
        """思考块：折叠展示（默认收起，主人点开看推理过程）。

        用 div.thinking 类 + <details> 嵌套实现折叠;思考过程单独走自定义 div。
        """
        if not thoughts:
            return ""
        joined = "\n".join(f"> {t.strip()}" for t in thoughts if t.strip())
        # 折叠（<details>）：最多 6 行可折叠，避免铺满屏幕
        return (
            '<div class="thinking">'
            '<details>'
            '<summary class="thinking-head">'
            f'思考过程（{len(thoughts)} 步）</summary>'
            '<pre class="thinking-body">'
            + _html_escape(joined) + '</pre>'
            '</details>'
            '</div>'
        )

    def _execs_html(self, execs: list) -> str:
        """命令执行块：终端风格（深色背景 + monospace 字体 + exit_code 标记）。"""
        if not execs:
            return ""
        rows = []
        for i, e in enumerate(execs):
            cmd = _html_escape(e.get("cmd", ""))
            output = _html_escape(e.get("output", ""))
            ec = int(e.get("exit_code", 0))
            # 颜色交给 CSS（.execs-exit.ok / .execs-exit），两套主题同步
            ec_state = "ok" if ec == 0 else "failed"
            ec_icon = "[完成]" if ec == 0 else "[失败]"
            rows.append(
                '<div class="execs-row">'
                f'<div class="execs-cmd-line">$ {cmd}</div>'
                f'<pre class="execs-output">{output}</pre>'
                f'<div class="execs-exit {ec_state}">'
                f'{ec_icon} exit_code={ec}</div>'
                '</div>'
            )
        head = (
            '<div class="execs-head">执行命令 · '
            + str(len(execs)) + '</div>'
        )
        return '<div class="execs">' + head + "".join(rows) + '</div>'

    def _file_edits_html(self, tools: list) -> str:
        """文件编辑块：从工具调用结果里抽 path 变更。
        只展示 write_file / edit_file / shell 类工具触发的"文件改动"。
        """
        if not tools:
            return ""
        edits = []
        for t in tools:
            # 容错：tests/legacy 可能传 (name, args) 二元组；生产是三元
            if len(t) == 3:
                name, args, _result = t
            else:
                name, args = t[:2]
            try:
                import json as _json
                a = _json.loads(args) if isinstance(args, str) else (args or {})
            except Exception:
                continue
            if not isinstance(a, dict):
                continue
            path = a.get("path") or a.get("file_path") or a.get("filepath") or a.get("file")
            content = a.get("content")
            if not path or not isinstance(path, str):
                continue
            if name not in ("create_file", "write_file", "edit_file", "replace_in_file"):
                continue
            edits.append({
                "path": path,
                "size": len(content) if isinstance(content, str) else 0,
                "preview": (content[:120] + "…") if isinstance(content, str) and len(content) > 120
                           else (content if isinstance(content, str) else ""),
            })
        if not edits:
            return ""
        rows = []
        for e in edits:
            rows.append(
                '<div class="file-edit-row">'
                f'<b>{_html_escape(e["path"])}</b>'
                f'&nbsp;<span class="file-edit-size">· {e["size"]} 字节</span>'
                '</div>'
            )
        head = (
            '<div class="file-edits-head">文件编辑 · '
            + str(len(edits)) + '</div>'
        )
        return '<div class="file-edits">' + head + "".join(rows) + '</div>'

    def _msg_mood_to_border(self) -> str:
        """把桌宠当前 mood 量化 → 心情色 token (signature 元素).

        state 为 None / quantize 失败 → mood-none (暖灰)
        mood HIGH → mood-high (樱粉, 热情)
        mood MID  → mood-mid (蜜桃, 温和)
        mood LOW  → mood-low (雾蓝, 低落)

        心情色是语义色板，但也要跟主题走：深色下旧色太暗（压深底只有 2.4:1），
        取深色档的亮一档才看得见（7.1:1）。

        配合 CHAT_MD_CSS 的 .msg-assistant border-left + 内联 style 覆盖,
        主人看到桌宠心情直接呈现在聊天气泡左边, 不需要专门看状态栏.
        """
        try:
            state = self._attached_state
            if state is None:
                return _mood_color("mood-none")
            q = state.quantize()
            mood = q.get("mood", "MID")
            if mood == "HIGH":
                return _mood_color("mood-high")
            if mood == "LOW":
                return _mood_color("mood-low")
            return _mood_color("mood-mid")
        except Exception:  # noqa: BLE001
            return _mood_color("mood-none")

    def _msg_html(self, msg: Message, *, streaming_meta: Optional[str] = None) -> str:
        """按已完成的 Message 渲染成 HTML 字符串 (MiniMax Code 风格线性流)。

        布局 (CSS 驱动):
            <div class="msg msg-{role}">
                <div class="msg-label">
                    <span class="who">{role_label}</span>
                    <span class="ts">{time}</span>
                </div>
                <div class="msg-body">
                    <!-- 工具/思考/命令/文件块 (assistant only, prepend) -->
                    <!-- markdown-rendered 文本 -->
                </div>
            </div>
        头像不再放在 chat 内,桌宠头顶像由 pet_window 显示。
        """
        if msg.role == "system":
            raw = (msg.content or "").replace("&", "&amp;").replace(
                "<", "&lt;").replace(">", "&gt;").replace("\n", "<br/>")
            return (
                '<div style="text-align:center;margin:10px 0;">'
                f'<span class="system-msg">{raw}</span></div>'
            )

        is_user = msg.role == "user"
        # 主人的消息标「主人」：中文应用，而且人设里桌宠就是这么称呼主人的
        # 桌宠自己：显示**说话当时**的人设名（换人设后老消息不会被改成新人设）
        role_label = "主人" if is_user else _html_escape(
            getattr(msg, "speaker", "") or self.char_cfg.name or "桌宠")

        # 空 content + 无 tools → 灰色 placeholder 提示
        # 流式时跳过 placeholder,由 _typing_dots_html 负责显示 dots
        raw = msg.content or ""

        # 压缩摘要条目：role 仍是 "user"（它要进 LLM 的历史，role 不能改），
        # 但**显示上绝不能冒充主人说话** —— 它是系统生成的上下文摘要，
        # 标成「主人」会让主人以为刚才那句是自己说的。渲染成一条独立的居中说明。
        #
        # 判定用**前缀**（app/agents/runtime/compaction.py::summary_entry_content 生成的正文
        # 一定以标记开头）：原来用 in 匹配，主人自己写「【历史摘要】」四个字
        # 也会被当成摘要条 —— 主人说的话被改标成「历史摘要」，等于替主人改口。
        if raw.lstrip().startswith(SUMMARY_MARKER):
            body = _html_escape(raw).replace("\n", "<br/>")
            return (
                '<div class="msg msg-summary">'
                '<div class="msg-label">'
                '<span class="who">历史摘要</span>'
                '<span class="ts">更早的对话已压缩</span>'
                "</div>"
                f'<div class="msg-body summary-body">{body}</div>'
                "</div>"
            )
        if (not raw.strip() and not (msg.tools or []) and not streaming_meta
                and not getattr(msg, "project_progress", [])):
            time_str = _format_time_short(msg.ts)
            label_html = (
                f'<div class="msg-label">'
                f'<span class="who">{role_label}</span>'
                f'<span class="ts">{time_str}</span>'
                f'</div>'
            )
            role_class = "msg-user" if is_user else "msg-assistant"
            return (
                f'<div class="msg {role_class}">'
                f'{label_html}'
                '<div class="msg-body">'
                '<span class="empty-msg-hint">'
                '[此消息内容为空，可能是早期生成失败]</span>'
                '</div>'
                '</div>'
            )

        # 清理内容
        raw = self._clean_content(raw)
        # 上传 / 拖图产生的 file:// URL 在 markdown 里 QTextBrowser 不一定 load;
        # 渲染前把 ![alt](file://...) 替换成 data: URL,让 QTextBrowser 自包含 base64 嵌图
        raw = self._inline_local_images_to_data_url(raw)

        # HTML 转义 + markdown 渲染 (两边都做 markdown;user 消息内容一般很短, 走 markdown 没副作用)
        body_html = self._render_markdown(raw)

        # 界面自己补的「已经帮主人搞定啦~」只在工具**真的成了**时才成立。
        # 工具失败时这句是假的（主人以为成功了，其实没成）—— 显示层换成
        # 诚实的说法；落库的原文不动（模型看到的历史保持原样）。
        if (not is_user) and raw.strip() == _UI_TOOL_DONE_TEXT \
                and self._tools_failed(getattr(msg, "tools", None)):
            body_html = (
                '<div class="msg-notice">%s</div>'
                % _html_escape(_UI_TOOL_DONE_FAIL_TEXT)
            )

        # 流式输出中:正文末尾追加「三点波浪」等待动画
        # 只要 streaming_meta 非空就显示 dots, 与 emotion 无关
        if not is_user and streaming_meta:
            # 还没出字 = 还在想；已经出字 = 正在写 —— 都说「正在输入」是假话
            body_html = body_html + self._typing_dots_html(
                "正在输入" if raw.strip() else "正在思考")

        # 工具/思考/命令/文件块 (assistant only, prepend 到 body 前)
        if not is_user:
            thoughts_html = self._thoughts_html(getattr(msg, "thoughts", []) or [])
            project_html = self._project_progress_html(getattr(msg, "project_progress", []) or [])
            execs_html = self._execs_html(getattr(msg, "execs", []) or [])
            file_edits_html = self._file_edits_html(msg.tools)
            # 传 id(msg) 让 _tool_steps_html 把折叠状态按消息分别存
            tools_html = (
                self._tool_steps_html(msg.tools, msg_id=id(msg))
                if (msg.tools and self._show_tool_steps) else ""
            )
            # 语音条：语音是「一条消息」，不受「显示工具步骤」那个开关影响
            voice_html = self._voice_bubbles_html(msg.tools, msg_ts=msg.ts)
            # 表情包：同样是一条消息（这一轮里已经单独画过的会跳过）
            sticker_html = self._sticker_bubbles_html(msg.tools)
            prepend = (project_html + thoughts_html + execs_html + file_edits_html
                       + tools_html + voice_html + sticker_html)
            if prepend:
                body_html = prepend + body_html

        time_str = _format_time_short(msg.ts)
        label_html = (
            f'<div class="msg-label">'
            f'<span class="who">{role_label}</span>'
            f'&nbsp;&nbsp;<span class="ts">{time_str}</span>'
            f'</div>'
        )
        role_class = "msg-user" if is_user else "msg-assistant"
        # signature 元素 — 桌宠消息左边 3px 心情色带
        # _msg_mood_to_border(quantize → mood HIGH/MID/LOW) 映射到 mood-high/mid/low
        # 没量化数据时 (state=None) 走 mood-none (暖灰)
        msg_style = ""
        if not is_user:
            try:
                border_color = self._msg_mood_to_border()
            except Exception:  # noqa: BLE001
                border_color = _mood_color("mood-none")
            msg_style = f' style="border-left:3px solid {border_color};"'
        # **对齐写进内联样式**（QQ 那样：主人的在右、她的在左，名字跟气泡同侧）。
        # Qt 富文本对「继承来的块对齐」最不可靠 —— 上一条主人消息是右对齐时，
        # 下一条（她的）名字会跟着右对齐 → 名字和气泡分家（owner 报的「名字错位」）。
        # 内联样式优先级最高，不吃继承。
        align = "right" if is_user else "left"
        if msg_style:
            msg_style = msg_style[:-1] + f' text-align:{align};"'
        else:
            msg_style = f' style="text-align:{align};"'
        content_html = f'{label_html}<div class="msg-body">{body_html}</div>'
        if is_user:
            bubble_style = self._BUBBLE_STYLE_USER
            app = QApplication.instance()
            manager = getattr(app, "_pet_theme_manager", None) if app else None
            if manager is not None:
                bubble_style = manager.translate(bubble_style)
            else:
                from app.core.qt.ui_theme import current_token
                bubble_style = re.sub(r"@([A-Za-z0-9_-]+)",
                                      lambda m: current_token(m[1], app), bubble_style)
            # 用户气泡跟着内容宽度走：不写死百分比宽度，
            # 只写一个「好」字时气泡也只包住那一个字，不再拖一条半屏宽的色带。
            content_html = (
                '<table align="right" cellspacing="0" cellpadding="0"><tr>'
                f'<td style="{bubble_style}">{content_html}</td></tr></table>')
        return (
            f'<div class="msg {role_class}"{msg_style}>'
            f'{content_html}'
            f'</div>'
        )

    def _clean_content(self, text: str) -> str:
        """清理消息内容:去掉首尾空白,字面量 \\n 转实际换行,折叠连续空行。

        \n\n 段间隔保留(语义需要),但 \n\n\n\n+ 折叠。
        """
        import re
        # 字面量 \n（反斜杠+n）→ 实际换行
        text = text.replace("\\n", "\n")
        # 折叠 3+ 连续空行 → 2 行
        text = re.sub(r"\n{3,}", "\n\n", text)
        # 去掉首尾空白
        text = text.strip()
        return text

    def _inline_local_images_to_data_url(self, text: str) -> str:
        """把 markdown 里的本地图片引用 (file:///) 替换成 data: URL,
        让 QTextBrowser 自包含 base64 嵌图。
        PyQt5 5.x 的 QTextBrowser 对 file:// 嵌图支持不稳,data: URL 稳定可靠。

        范围:
          - 只处理 markdown 形式 `![alt](file:///...)`, 扫的是 image 链接
          - file 存在 + size < 8 MiB 才 inline (太大直接显示 file:// 文字)
          - 非 file:// 引用 (http/https/data:) 原样保留
          - 失败 fallback: 保持原 file:// 文字, 不抛异常

        还支持项目内相对路径 (assets/uploads/xxx.png), 按 self._uploads_dir()
        解析; 文件找不到时替换成「[图片已丢失: <basename>]」让主人知道是哪张图
        没了, 不再是空白方块。
        """
        import re as _re
        import base64 as _b64
        # markdown image 形 ![alt](URL) — 抓 alt + url
        # URL 可以是 file:///, http(s)://, data:, 或项目内相对路径 (含 assets/ 开头)
        pattern = _re.compile(r'!\[([^\]]*)\]\(([^)\s]+)\)')

        uploads_root = self._uploads_dir() if hasattr(self, "_uploads_dir") else None
        # _uploads_dir = project_root / "assets" / "uploads", 解相对路径用
        # project_root (uploads_root.parent.parent), 不是 uploads_root.parent
        project_root = uploads_root.parent.parent if uploads_root is not None else None

        def _resolve_local_path(url: str) -> Optional[Path]:
            """把 url 解析成可读 file path; 非本地或解析失败返 None。"""
            if url.startswith("file:///"):
                try:
                    from urllib.parse import urlsplit
                    from urllib.request import url2pathname
                    return Path(url2pathname(urlsplit(url).path))
                except Exception:
                    return None
            # 项目内相对路径 (assets/uploads/xxx.png)
            if project_root is not None and (
                url.startswith("assets/")
                or url.startswith("./assets/")
            ):
                rel = url.lstrip("./")
                return project_root / rel
            return None

        def _replace(m: "re.Match[str]") -> str:
            alt = m.group(1) or "图片"
            url = m.group(2)

            # http(s):// data: → 原样保留
            if url.startswith(("http://", "https://", "data:")):
                return m.group(0)

            p = _resolve_local_path(url)
            if p is None:
                return m.group(0)
            if not p.is_file():
                # 文件丢失给清晰提示,不再空白
                return f"*[图片已丢失: {p.name}]*"
            try:
                st = p.stat()
            except OSError:
                return f"*[图片读取失败: {p.name}]*"
            if st.st_size > 8 * 1024 * 1024:
                return m.group(0)
            # 记忆化：同一张图在流式期间会被反复编码（每秒 ~2.6 次），
            # 按 (路径, mtime, size) 命中缓存就不用再读盘 + base64。
            try:
                cache_key = (str(p.resolve()), st.st_mtime_ns, st.st_size)
            except OSError:
                cache_key = (str(p), st.st_mtime_ns, st.st_size)
            cached = self._img_data_url_cache.get(cache_key)
            if cached is not None:
                self._doc_has_inline_images = True
                self._img_open_map[_img_open_key(cached)] = p.resolve().as_uri()
                return f"![{alt}]({cached})"
            try:
                data = p.read_bytes()
            except OSError:
                return f"*[图片读取失败: {p.name}]*"
            ext = p.suffix.lower().lstrip(".")
            mime = {
                "png": "image/png",
                "jpg": "image/jpeg",
                "jpeg": "image/jpeg",
                "gif": "image/gif",
                "bmp": "image/bmp",
                "webp": "image/webp",
            }.get(ext, "application/octet-stream")
            b64 = _b64.b64encode(data).decode("ascii")
            data_url = f"data:{mime};base64,{b64}"
            # 只缓存小图（base64 后体积翻倍），条目数也封顶，别把内存吃光
            if len(data) <= self._IMG_CACHE_MAX_BYTES:
                if len(self._img_data_url_cache) >= self._IMG_CACHE_MAX_ENTRIES:
                    self._img_data_url_cache.clear()
                self._img_data_url_cache[cache_key] = data_url
            self._doc_has_inline_images = True
            self._img_open_map[_img_open_key(data_url)] = p.resolve().as_uri()
            return f"![{alt}]({data_url})"

        return pattern.sub(_replace, text)

    def _render_markdown(self, text: str) -> str:
        from .markdown import render_markdown
        try:
            width = self.chat_view.viewport().width()
        except Exception:
            width = 0
        return render_markdown(text, viewport_width=width, image_map=self._img_open_map)

    def _insert_placeholder(self, msg: Message) -> int:
        """在 chat_view 文档末尾插入占位 div，返回该 div 起始的字符位置（作为 patch anchor）。

        PR-fix-line-breaks: cursor.insertHtml() 不会自动创建新 <p>，必须 insertBlock()
        强制开始新段落，否则消息会全部挤在同一个 <p> 里。
        """
        html = self._streaming_html(False)
        cursor = self.chat_view.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        # 记录 anchor（插入前的位置），后续 refresh 从 anchor 到末尾删除旧内容
        anchor = cursor.position()
        cursor.insertHtml(html)
        cursor.insertBlock()  # 强制新段落：下一条消息会从新 <p> 开始
        sb = self.chat_view.verticalScrollBar()
        sb.setValue(sb.maximum())
        return anchor

    def _insert_msg_html(self, cursor, html: str, *, is_user: bool) -> None:
        """插入一条消息的 HTML，并把**对齐写进块格式**。

        Qt 富文本里 CSS 的 text-align **盖不住**「插入时继承来的块对齐」——
        上一条是右对齐（主人）时，下一条（她的）名字会跟着右对齐 →
        名字和气泡分家（owner 报的「名字错位」）。
        QQ 的做法：主人的消息靠右、她的靠左，**名字跟气泡同侧**。
        """
        try:
            from app.core.qt.qt_compat import Qt
            fmt = cursor.blockFormat()
            fmt.setAlignment(Qt.AlignmentFlag.AlignRight if is_user
                            else Qt.AlignmentFlag.AlignLeft)
            cursor.setBlockFormat(fmt)
        except Exception:  # noqa: BLE001
            pass
        cursor.insertHtml(html)

    def _render_message(self, msg: Message, streaming: bool = False) -> None:
        """渲染一条消息到 chat_view 末尾，强制独立段落。

        滚动到最底改用 QTimer.singleShot(0, ...) 延迟到下一事件循环。
        老代码直接 sb.setValue(sb.maximum()) 在 insertHtml 后立即调 —— 这时
        layout 还没完成, sb.maximum() 可能是旧值, 看着像「没滚到底」。
        延迟 0ms 让 chat_view 先 layout 完再算滚动条, 之后 setValue(maximum) 准。
        """
        sb = self.chat_view.verticalScrollBar()
        follow = sb.value() >= sb.maximum() - 4
        html = self._msg_html(msg)
        cursor = self.chat_view.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        self._insert_msg_html(cursor, html, is_user=(msg.role == "user"))
        cursor.insertBlock()
        # 延后到下一事件循环再滚, 让 layout 把 scroll bar maximum 算准
        if follow and not getattr(self, "_rebuilding_chat", False):
            QTimer.singleShot(0, self._latest_messages.jump)
