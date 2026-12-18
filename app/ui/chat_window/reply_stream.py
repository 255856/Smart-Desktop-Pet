"""回复增量显示与逐句投递；模型流式设置优先于语音和节拍。"""
from __future__ import annotations

import logging
import time
from app.core.qt.qt_compat import QTextCursor
from .message import Message
from .utils import compute_reply_gap_ms, reply_pacing_settings, split_reply_sentences

log = logging.getLogger(__name__)


class ReplyStream:
    def _on_chunk(self, tok: str) -> None:
        if getattr(self, "_user_stopped", False):
            return
        if tok:
            # 第一个字到了 = 有进展，首字预算换成整轮预算
            self._note_turn_progress()
        if self._current_bot_msg is None:
            return
        from app.agents.llm.response import (sanitize_text)
        # 原始累积（worker 来的 token 已做流式安全清洗）；最终文本以 _on_done(full) 为准
        self._streaming_raw = (self._streaming_raw or "") + tok
        # 流式渲染统一走最终规范：聊天窗也不闪现 CoT / 规则复读 / 英文思考。
        # 占位气泡的 content 直接存清洗后的显示文本（CoT 阶段保持空 → 三点动画）。
        #
        # 清洗整段累积文本是 O(累积长度)；每个 token 都做一遍 → 总开销 O(n²)。
        # 改成按累积增长量节流：值跟以前完全一样（同一个函数、同一个输入），
        # 只是更新点变稀。第一块 token 必算（气泡要立刻有内容）。
        changed = False
        now = time.monotonic()
        growth = len(self._streaming_raw) - self._san_len
        # Geometric growth bounds repeated full scans during bursts. A timed
        # update keeps normal network streaming responsive; finalization always
        # performs the full authoritative normalization in _on_done.
        step = max(self._SAN_STEP, self._san_len // 16)
        if (self._san_len == 0 or growth >= step
                or (growth > 0
                    and now - getattr(self, "_san_updated_at", now) >= 0.05)):
            self._san_updated_at = now
            self._san_len = len(self._streaming_raw)
            sanitized = sanitize_text(self._streaming_raw,
                                      grounded_texts=self._reply_source_texts()).strip()
            changed = sanitized != self._streaming_san
            self._streaming_san = sanitized
        else:
            sanitized = self._streaming_san
        if changed:
            self._current_bot_msg.content = sanitized
        show_live = bool(getattr(getattr(self, "llm_cfg", None), "stream", True))
        if show_live and changed and getattr(self, "_reply_pacing_on", False):
            # 逐句投递：成句的部分排队发出去；占位气泡显示「已发的句子 + 尾巴」
            self._pacing_feed(sanitized)
            # content 要存**已显示的全文**（已发句子 + 尾巴），不是只有尾巴：
            # 出错 / 叫停时走的是 _current_bot_msg 的渲染路径，
            # 这里只留尾巴的话，主人已经看到的句子会被整段抹掉。
            self._current_bot_msg.content = self._paced_text()
            self._refresh_streaming_message()
        elif show_live and changed and self._streaming_shows_live():
            self._refresh_streaming_message()
        # Trace：累计的原始文本。原先每个 token 写一行（一次 sqlite commit + fsync，
        # 实测 6.5 ms/token → 40 tok/s 时每秒白占 260 ms GUI 线程）。
        # 现在攒批 + 定时 flush：Dashboard 只取最后一条 accumulated
        # （app/modules/console/dashboard.py:409 遍历 text 事件取最后一个 accumulated），
        # 所以中途合并不影响显示效果。
        if self.trace is not None and self._trace_run_id and tok:
            self._trace_text_buf.append(tok)
            if not self._trace_flush_timer.isActive():
                self._trace_flush_timer.start()
        # 同步桌宠头顶气泡（与聊天窗同一份清洗后文本，口型同步也用它）
        if changed and sanitized and show_live:
            visible = self._current_bot_msg.content
            if visible and visible != getattr(self, "_last_pet_text", ""):
                self._last_pet_text = visible
                self.streaming_chunk.emit(visible)
            # **逐句 prepare**：每收完一句话立即启动后台 QThread 准备 TTS
            self._tts_drain_sentences(sanitized)

    def _streaming_shows_live(self) -> bool:
        """流式开关开启时，文字立即显示；语音准备在后台独立进行。"""
        # 控制台的流式选项优先；语音准备不应阻塞文字。
        if getattr(self.llm_cfg, "stream", True):
            return True
        if not getattr(self.char_cfg, "tts_enabled", False) or self.tts is None:
            return True
        return not self._voice_auto_read_enabled()

    # ------------------------------------------------------------------
    # 逐句投递（qq-bridge 那种「一句话一条消息」）
    #
    # owner 原话：「回复还是一下子蹦出来…我需要按照 qq-bridge 一样一句话
    # 一句话回复」。所以：模型每说完一句，就作为**一条独立气泡**发出去，
    # 句与句之间隔一小会儿（默认 1~3 秒，配置在 companion_config.yaml）。
    #
    # 三条硬规矩：
    # **模型看到的历史不变** —— 落库 / 进 history 的还是**一整条**
    #      assistant 消息（拆句只是「显示层」的事）；
    # **一个字都不能丢** —— 气泡拼回去 == 原回复（切分点上少了空白而已）；
    # **主人叫停就不发了** —— 剩下的句子直接作废。
    # ------------------------------------------------------------------

    def _reply_pacing_config(self) -> dict:
        """逐句投递的设置（companion_config.yaml 的 reply_pacing 段）。"""
        cfg = getattr(self, "_reply_pacing_cfg", None)
        if cfg is None:
            try:
                cfg = reply_pacing_settings()
            except Exception:  # noqa: BLE001 —— 配置读不到也别不说话
                cfg = {}
            if not cfg:
                cfg = {
                    "enabled": True, "min_gap_ms": 1000, "max_gap_ms": 3000,
                    "long_gap_probability": 0.0, "long_gap_min_ms": 5000,
                    "long_gap_max_ms": 10000, "max_chars_per_bubble": 200,
                }
            self._reply_pacing_cfg = cfg
        return cfg

    def _reply_pacing_enabled(self) -> bool:
        """这一轮要不要逐句投递（默认要 —— owner 就是为这个提的需求）。"""
        try:
            return bool(self._reply_pacing_config().get("enabled", True))
        except Exception:  # noqa: BLE001
            return True

    def _reply_pacing_reset(self) -> None:
        """新一轮开始：把逐句投递的状态清干净。"""
        # 只有「文字是实时往外蹦」的时候才逐句投递 ——
        # TTS 开着且要朗读时，文字本来就跟着音频一句一句出（音画同步那条路），
        # 那条路上再插一层间隔会把音画同步弄乱。
        try:
            live = bool(self._streaming_shows_live())
        except Exception:  # noqa: BLE001
            live = True
        self._reply_pacing_on = self._reply_pacing_enabled() and live
        self._reply_queue = []
        self._last_pet_text = ""
        self._reply_sent = []
        self._reply_sent_pos = 0
        self._reply_tail = ""
        self._reply_last_sent_ts = 0.0
        self._reply_final = False
        self._reply_stopped = False
        self._reply_tools_shown = 0
        self._reply_base_text = ""
        try:
            self._reply_pacer.stop()
        except Exception:  # noqa: BLE001
            pass

    def _reply_pacing_limit(self) -> int:
        """一个气泡最多多少字（超了按次要标点 / 长度拆）。"""
        try:
            return int(self._reply_pacing_config().get(
                "max_chars_per_bubble", 200))
        except Exception:  # noqa: BLE001
            return 200

    def _reply_sent_has(self, sentence: str) -> bool:
        """这句是不是已经发过了 / 已经排队了（重扫时去重）。

        队列里也要查 —— 排队但还没发出去的句子，在 _on_done 重新扫一遍
        的时候不能又排一次（否则同一句话会出现两条气泡）。
        """
        key = "".join(str(sentence).split())
        if not key:
            return True
        for done in list(self._reply_sent) + list(self._reply_queue):
            if "".join(str(done).split()) == key:
                return True
        return False

    def _pacing_feed(self, accumulated: str) -> None:
        """把累积文本里**已经成句**的部分排进队列。

        尾巴（还没成句的那半句）留在占位气泡里，等下一段文字到了再拼。
        """
        if not getattr(self, "_reply_pacing_on", False):
            return
        if getattr(self, "_reply_stopped", False):
            return
        if not accumulated:
            return
        rescanned = False
        if len(accumulated) < self._reply_sent_pos:
            # 清洗后的文本跳变了（sanitize 会回头改字）→ 从头重扫
            self._reply_sent_pos = 0
            rescanned = True
        scan = accumulated[self._reply_sent_pos:]
        try:
            sentences, tail = split_reply_sentences(
                scan, self._reply_pacing_limit())
        except Exception:  # noqa: BLE001
            return
        self._reply_sent_pos = len(accumulated) - len(tail)
        self._reply_tail = tail
        if rescanned:
            # 从头重扫：已经发过的不再发一遍（文本变过，位置对不上了）
            fresh = [s for s in sentences if not self._reply_sent_has(s)]
        else:
            # 增量扫描：扫描位置保证这些都是**新出现的**句子 ——
            # 模型真连说两遍一样的（「好的。好的，我马上来。」）两句都要发出来，
            # 不能按文本全等去重（那会把第二句静默吞掉）。
            fresh = list(sentences)
        if fresh:
            self._pacing_enqueue(fresh)

    def _pacing_enqueue(self, sentences: list) -> None:
        """句子排进队列，并安排下一次发送。"""
        if not sentences or getattr(self, "_reply_stopped", False):
            return
        self._reply_queue.extend(sentences)
        if not self._reply_pacer.isActive():
            self._reply_pacer.start(self._pacing_next_delay_ms())

    def _pacing_next_delay_ms(self) -> int:
        """下一句什么时候发（毫秒）。

        · 第一句**立刻**发（一句的回复不许磨蹭）；
        · 之后按配置随机 1~3 秒 —— **无条件**等这一下
          （跟 qq-bridge 的 sendMessagesV2 一个路子：两条消息之间就是有间隔）。
        """
        if not self._reply_sent:
            return 0
        try:
            gap = compute_reply_gap_ms(self._reply_pacing_config())
        except Exception:  # noqa: BLE001
            gap = 1000
        return max(0, int(gap))

    def _on_reply_pacer_tick(self) -> None:
        """节拍器到点：发下一句。"""
        if getattr(self, "_reply_stopped", False):
            self._reply_queue = []
            return
        if self._reply_queue:
            sentence = self._reply_queue.pop(0)
            self._reply_sent.append(sentence)
            self._reply_last_sent_ts = time.monotonic()
            try:
                self._render_reply_bubble(sentence)
            except Exception:  # noqa: BLE001
                log.exception("逐句投递渲染失败")
        if self._reply_queue:
            # 还有下一句 → 按间隔排下一次
            self._reply_pacer.start(self._pacing_next_delay_ms())
            return
        # 队列空了：模型也说完了 → 收尾
        if getattr(self, "_reply_final", False):
            self._finish_reply_pacing()

    def _paced_text(self) -> str:
        # 已经排队的整句先显示，再跟上未成句的尾巴，避免跳读。
        return "".join(self._reply_sent) + ("" if self._reply_queue else self._reply_tail)

    def _reply_bubble_message(self) -> Message:
        """当前这条回复对应的**气泡**消息（一条回复只有一个气泡）。

        内容 = 已经发出的句子 + 还没成句的尾巴；工具块跟着这个气泡走。
        """
        visible = self._paced_text()
        try:
            tools = list(getattr(self._current_bot_msg, "tools", None) or [])
        except Exception:  # noqa: BLE001
            tools = []
        return Message(
            role="assistant",
            content=visible,
            emotion=getattr(self._current_bot_msg, "emotion", None),
            speaker=self.char_cfg.name,
            tools=tools,
            project_progress=list(getattr(self._current_bot_msg, "project_progress", []) or []),
        )

    def _reply_placeholder_html(self) -> str:
        """占位气泡的 HTML：已经发出的句子 + 尾巴 + 打字指示器。

        **一条回复只有一个气泡**：逐句投递时是把这个气泡的正文加长，
        不是每句新建一个气泡 —— 否则一条回复会挂好几个名字和时间
        （owner 截图：每句后面都跟一次「大肥鱼 21:37」）。
        """
        return self._msg_html(self._reply_bubble_message(), streaming_meta="typing…")

    def _streaming_html(self, finished: bool) -> str:
        """流式占位气泡该显示什么。"""
        if finished:
            return self._msg_html(self._current_bot_msg)
        if not getattr(self.llm_cfg, "stream", True) and not self._reply_final:
            return self._msg_html(Message(
                role="assistant", content="", speaker=self.char_cfg.name,
                tools=list(self._current_bot_msg.tools or []),
                project_progress=list(getattr(self._current_bot_msg, "project_progress", []) or []),
            ), streaming_meta="typing…")
        if getattr(self, "_reply_pacing_on", False):
            return self._reply_placeholder_html()
        return self._msg_html(self._current_bot_msg, streaming_meta="typing…")

    def _render_reply_bubble(self, sentence: str) -> None:
        """把这一句并进**同一个**回复气泡（名字/时间只出现一次）。

        原来每句都新建一个带 msg-label 的完整气泡 → 一条回复挂了好几个名字
        （owner 截图：每句后面都跟一次「大肥鱼 21:37」），而且视图跟
        history 对不上（history 里只有一条消息 → 重建历史后形状变了）。
        现在：整条回复一个气泡，逐句只是把气泡正文加长。
        """
        if getattr(self, "_streaming_anchor_pos", None) is None:
            # 没有占位气泡（理论上不该发生）→ 退化成普通追加
            cursor = self.chat_view.textCursor()
            cursor.movePosition(QTextCursor.MoveOperation.End)
            cursor.insertHtml(self._reply_placeholder_html())
            cursor.insertBlock()
            return
        # 正文与气泡保持一致（出错 / 收尾时都拿它当权威来源）
        self._current_bot_msg.content = self._paced_text()
        if self.llm_cfg.stream and self._current_bot_msg.content != self._last_pet_text:
            self._last_pet_text = self._current_bot_msg.content
            self.streaming_chunk.emit(self._last_pet_text)
        # 从锚点重画整个气泡：正文变长、名字还是只有一个
        self._refresh_streaming_message()

    def _pacing_feed_final(self, text: str) -> None:
        """收尾：把最后一段（可能没有句末标点）也排进队列。"""
        try:
            sentences, tail = split_reply_sentences(
                text, self._reply_pacing_limit(), split_tail=True)
        except Exception:  # noqa: BLE001
            sentences, tail = [], ""
        fresh = [s for s in sentences if not self._reply_sent_has(s)]
        if tail and not self._reply_sent_has(tail):
            fresh.append(tail)
        if fresh:
            self._pacing_enqueue(fresh)
        self._reply_tail = ""

    def _flush_reply_extras(self) -> None:
        """空实现：最终气泡已带全文与全部工具块（保留以兼容老调用点）。

        原来这里会**另外**补两条气泡：正文尾部追加的多模态产物、
        以及最后一句之后才跑完的工具块。
        现在一条回复只有一个气泡，最终气泡（_current_bot_msg）本身
        就带全文 + 全部工具块 —— 再补一份就是重复。
        """
        return
    def _flush_pacing_tail(self) -> None:
        """叫停 / 收尾：尾巴并进**同一条**气泡（没有尾巴就删掉占位）。"""
        anchor = getattr(self, "_streaming_anchor_pos", None)
        if anchor is None:
            return
        tail = (getattr(self, "_reply_tail", "") or "").strip()
        try:
            if tail:
                # 尾巴是这条回复的一部分 → 并进气泡（名字只出现一次）
                self._reply_tail = tail
                self._current_bot_msg.content = ("".join(self._reply_sent) + tail)
                self._refresh_streaming_message(finished=True)
                # **别清 anchor**：收尾还要把这条气泡换成最终消息；
                # 清了就变成「碎片气泡 + 又追加一条完整气泡」= 同一条回复显示两次。
            else:
                cursor = self.chat_view.textCursor()
                cursor.setPosition(anchor)
                cursor.movePosition(QTextCursor.MoveOperation.End,
                                 QTextCursor.MoveMode.KeepAnchor)
                cursor.removeSelectedText()
                self._streaming_anchor_pos = None
        except Exception:  # noqa: BLE001
            log.exception("逐句投递收尾（尾巴）失败")
        self._reply_tail = ""

    def _finish_reply_pacing(self) -> None:
        """逐句投递送完了 → 正式收尾（写历史 / 落库 / 通知桌宠）。"""
        # 正文尾部追加的多模态产物、以及最后才跑完的工具块，
        # 都已经在**最终那条气泡**里（_current_bot_msg 带全文 + 全部工具），
        # 不用再单独补气泡 —— 补了会跟最终气泡重复一份。
        self._finalize_reply()
