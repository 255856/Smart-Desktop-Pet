"""Tool cards rendered from authoritative execution state."""


class ToolRendering:
    @staticmethod
    def _tools_failed(tools: list) -> bool:
        """这一轮的工具有没有没成的（按信封状态判，不看文本）。

        用来判断界面补的那句「已经帮主人搞定啦~」还成不成立。
        """
        from .utils import _unpack_tool, _tool_status
        for t in (tools or []):
            try:
                _name, _args, result, status = _unpack_tool(t)
            except Exception:  # noqa: BLE001
                continue
            if _tool_status(result, status) != "ok":
                return True
        return False


    def _tool_note_html(self, name: str, status: str, result: str) -> str:
        """工具步骤下面的附注：失败原因 / 语音产物。

        - 不是成功 → 工具自己给的**原因**（第一行，截断）；
          原来卡片只写一个「[失败]」，主人看不到失败在哪一步。
        - 语音工具成功 → 时长 / 体积 / 音频落盘路径；
          语音是听得见的动作，界面上必须留痕。

        两样都来自工具自己的结果文本，不是界面编的；解析不出来就不显示。
        """
        from .utils import _html_escape, _tool_fail_reason, _voice_result_note
        if status != "ok":
            reason = _tool_fail_reason(result)
            if not reason:
                return ""
            return '<div class="tool-reason">%s</div>' % _html_escape(reason)
        note = _voice_result_note(name, result)
        if not note:
            return ""
        return '<div class="tool-note">%s</div>' % _html_escape(note)


    @staticmethod
    def _tools_tail_summary(states: list) -> str:
        """折叠态预览行尾的汇总：后面几步有没有没成的。

        原来折叠态只显示第一条工具的状态 —— 第一步成功、第五步失败时，
        主人只看到一片成功标记，失败被藏起来了。这里如实说出来。
        """
        rest = list(states[1:]) if len(states) > 1 else []
        words = []
        for st, label in (("fail", "失败"), ("cancel", "取消"),
                          ("rejected", "桌宠拒绝")):
            c = rest.count(st)
            if c:
                words.append("%d 步%s" % (c, label))
        if not words:
            return ""
        return '<span class="tools-tail">（另有 %s）</span>' % "、".join(words)


    def _tool_steps_html(self, tools: list, msg_id: int = 0) -> str:
        """把工具调用渲染成步骤卡片（编号 + 英文工具名 + 中文小提示 + 动作目标 + 成败状态）。

        工具先于最终回答执行，故卡片置于气泡正文上方；工具结果不进 TTS。
        head 文本里只显示「已执行操作 · N ▾ / ▴」,不再出现"点击展开"字样。
        按消息分别记折叠状态:URL 用 `cmd:toggle_tools#{msg_id}` 编码。
        """
        from .utils import (_tool_status, _html_escape, _unpack_tool, _tool_display,
                       _tool_step_class, _CIRCLED_NUMS, tool_phase, _unpack_status_mark)
        if not tools:
            return ""
        rows = []
        states = []
        for i, t in enumerate(tools):
            name, args, result, tool_status = _unpack_tool(t)
            # 英文工具名是**主**（专业、像日志），中文标签只当副的小提示
            en_name, cn_name, target = _tool_display(name, args)
            # 成败用**信封状态**（有的话），不再从结果文本猜
            status = _tool_status(result, tool_status)
            status = self._voice_job_display_status(name, result, status)
            # 语音是两段式的：合成任务还在跑的那一步**不是完成**，是「进行中」。
            # 原来这里打 [完成]，主人以为歌已经唱好了（任务 json 的 stage 在跑
            # 的时候顺手带上，界面就不是一个不动的字）。
            controls = self._voice_job_controls(name, args, result)
            pending_stage = self._voice_job_pending_stage(name, result)
            states.append(status)
            # 状态类名（.ok / .failed / .cancelled / .rejected）→ 颜色走 CSS，
            # 两套主题同步；原来失败行和成功行长得一模一样（CSS 里的
            # .tool-row.failed 一直没被渲染端用上）。
            state = _tool_step_class(status)
            num = _CIRCLED_NUMS[i] if i < len(_CIRCLED_NUMS) else str(i + 1)
            if pending_stage:
                mark = '<span class="tool-mark tool-ok">[进行中]</span>'
            elif status == "cancel":
                mark = '<span class="tool-mark tool-cancelled">⊘ 取消</span>'
            elif status == "fail":
                mark = '<span class="tool-mark tool-failed">[失败]</span>'
            elif status == "rejected":
                # 桌宠拒绝（companion REJECT/REFUSE）——不是「完成」
                mark = '<span class="tool-mark tool-rejected">[桌宠拒绝]</span>'
            else:
                mark = '<span class="tool-mark tool-ok">[完成]</span>'
            target_html = (
                f'<span class="tool-target">· <b>{_html_escape(target)}</b></span>'
                if target else ""
            )
            # 工具名后面的中文说明**不要**（owner：「查看本机音色/唱几句这种不要」）——
            # 只留阶段（读取中 / 写入中 / 合成中…），说明信息去工具手册里查。
            cn_html = ""
            phase = pending_stage or tool_phase(name)
            rows.append(
                f'<div class="tool-row {state}">'
                f'<span class="tool-num">{num}</span>'
                f'<span class="tool-phase">{_html_escape(phase)}</span>'
                f'<span class="tool-name">{_html_escape(en_name)}</span>'
                f'{cn_html}'
                f'{target_html}'
                f'<span class="tool-mark-cell">{mark}{controls}</span>'
                '</div>'
                + self._tool_note_html(name, status, result)
            )
        n = len(tools)
        collapsed = self._tools_collapsed_by_msg.get(
            msg_id, self._tools_collapsed_default)
        # URL 编码 msg_id 用 fragment (#N)。
        # 用**页内锚点**（#tools-N）而不是自定义 scheme（cmd:toggle_tools#N）：
        # QTextBrowser 默认 openLinks=True，点自定义 scheme 的链接会让 Qt 调 setSource()
        # **把整份文档换掉** → 聊天区先清空再重建（owner 看到的就是「点一下就空白」）。
        # 页内锚点 Qt 只当成「跳到本文档的某个锚点」，不换文档 → 没有闪烁。
        url = f"#tools-{msg_id}"
        if collapsed:
            # 折叠态:head + 第一条工具预览;head 文字「已执行操作 · N ▾」
            # 不出现"点击展开"字样,只靠箭头指示
            first_name, first_args, first_result, first_status = _unpack_tool(tools[0])
            first_en, _first_cn, first_target = _tool_display(first_name, first_args)
            # 折叠态是主人**默认**看到的样子 —— 合成还在跑的那一步，
            # 这里也必须写「进行中·阶段」，不能打一个对勾假装完成了。
            first_pending = self._voice_job_pending_stage(first_name, first_result)
            first_controls = self._voice_job_controls(first_name, first_args, first_result)
            first_display_status = self._voice_job_display_status(
                first_name, first_result, _tool_status(first_result, first_status))
            first_mark = ('<span class="tool-mark tool-ok">[%s]</span>'
                          % _html_escape(first_pending)) if first_pending \
                else _unpack_status_mark(first_result, first_display_status)
            preview = (
                '<div class="tools-preview">'
                '▸ ' + _html_escape(first_en) +
                # 中文说明同样不要（owner）；折叠态只留工具名 + 目标 + 状态
                (' · ' + _html_escape(first_target[:40]) if first_target else '') +
                '  ' + first_mark + first_controls +
                self._tools_tail_summary(states) +
                '</div>'
            )
            return (
                '<div class="tools">'
                f'<a href="{url}" class="tools-head-link">'
                f'已执行操作 · {n}&nbsp;&nbsp;▾'
                '</a>'
                + preview +
                '</div>'
            )
        # 展开态:head + 完整列表 + 收起箭头
        return (
            '<div class="tools">'
            f'<a href="{url}" class="tools-head-link">'
            f'已执行操作 · {n}&nbsp;&nbsp;▴'
            '</a>'
            '<div class="tools-body">' + "".join(rows) + '</div>'
            '</div>'
        )
