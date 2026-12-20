"""桌宠端适配器。Qt 窗口、动画、角色帧均由主线程访问。"""

from __future__ import annotations

import threading
import time

from .service import APPS, GROUPS, REVIEW


class DesktopBridge:
    def __init__(self, ui):
        self.ui = ui
        self.last_frame = 0
        self.frame = None
        self._frame_lock = threading.Lock()
        self.thinking = set()

    def state(self):
        snap = self.ui.state_mgr.latest_snapshot()
        return dict(
            name=self.ui.cfg.character.name,
            level=snap.level,
            mood=round(snap.mood),
            strength=round(snap.strength),
            satiety=round(snap.satiety),
        )

    def agent(self, service, device, thread):
        from app.agents.tools import ToolRegistry
        from .commands import desktop_tool, music_request

        options = service._device(device)["options"]
        allowed = set().union(*(GROUPS.get(key, set()) for key in options))

        def create():
            reg = ToolRegistry(mobile=True)
            brain = self.ui.brain
            if brain.cfg.brain.tools_enabled:
                for name in sorted(allowed):
                    tool = brain.tool_registry.get(name)
                    if tool:
                        reg.register(desktop_tool(tool) if name == "desktop_control" else tool)
            reg.seal_baseline()
            prompt = (
                brain.cfg.character.persona + "\n主人正在手机上与你对话。只使用以下可用工具，"
                "缺少工具时说明手机端当前可用范围，不猜测授权原因。等待实际回执，拒绝或结果未知时不得重试。\n"
                + (", ".join(reg.names()) or "仅聊天，无工具")
            )
            if "mail" in options:
                prompt += "\n发信先用 lookup_email 核对收件人，回复先用 search_mail 核对原信。"
            if "desktop" in options:
                prompt += "\n只可打开以下应用，禁止传入路径。" + "、".join(sorted(APPS))
                prompt += "\n桌面操作只按手机工具列出的动作执行，每批先让主人核对。只用明确应用名，不能使用当前窗口。"
            if "notes" in options:
                prompt += f"\n只允许在 {service.notes} 目录读或新建 txt、md 便签。"
            agent = brain.create_agent(thread_id=thread, persona=prompt, registry=reg)
            # 手机仅使用显式传入的对话历史，避免权限切换后沿用旧 checkpoint。
            agent.cfg = agent.cfg.model_copy(
                update={"project_orchestration": False, "enable_checkpointer": False}
            )
            agent.include_memory = "memory" in options
            agent.level_getter = lambda: self.ui.state_mgr.latest_snapshot().level
            agent.set_companion_state(self.ui.state)
            gate = agent._confirm_ctrl
            if gate is None:
                agent.close()
                raise RuntimeError("手机工具确认服务未就绪")
            gate.tool_filter = lambda name, args: bool(reg.get(name)) and service.permits(device, name, args)
            gate.tool_denial = lambda name, args: service.denial(device, name, args)
            if reg.get("desktop_control"):
                agent.desktop_request = lambda text: music_request(text, service.recent_questions(device))
            gate.confirm_always = REVIEW
            agent.on_confirm_needed(lambda call_id, name, args: service.confirm(device, name, args))
            return agent

        return self.ui._main_call(create)

    def history(self, device=None):
        def read():
            cw = self.ui._ensure_chat()
            # 窗口保有原文。模型侧的摘要、裁剪及临时计划均不应成为聊天气泡。
            visible = cw._view_history
            if visible is None:
                visible, start = cw.history, cw._ctx_start
            else:
                start = cw._view_ctx_start
            recent = visible[max(start, len(visible) - 20):]
            current = cw._current_bot_msg
            if (device and cw._generating and current and current.content
                    and not any(m is current for m in recent)):
                recent.append(current)
            messages = []
            for msg in recent[-20:]:
                if msg.role not in ("user", "assistant") or not msg.content:
                    continue
                item = {"role": msg.role, "content": msg.content[:16000]}
                if device and msg.mobile_source and msg.mobile_source[0] == device:
                    item["run"] = msg.mobile_source[1]
                messages.append(item)
            return messages

        return self.ui._main_call(read)

    def publish(self, question, answer, can_share, *, source, finished):
        from app.ui.chat_window.message import Message
        from app.core.qt.qt_compat import QTimer
        from app.modules.voice.character import parse_reply

        def append():
            if not can_share():
                finished()
                return
            cw = self.ui._ensure_chat()
            if cw._generating:
                QTimer.singleShot(400, append)
                return
            try:
                for role, text in (("user", question), ("assistant", parse_reply(answer).text or answer)):
                    msg = Message(role=role, content=text, mobile_source=source)
                    cw._record_chat_message(msg)
                    cw.chat_store.add(role, text)
                    cw._render_message(msg)
            finally:
                finished()

        self.ui._main_call(append)

    def animate(self, run, phase, text="", emotion=""):
        from app.modules.voice.character import parse_reply, guess_emotion

        def change():
            ui = self.ui
            if phase == "start":
                self.thinking.add(run)
            else:
                self.thinking.discard(run)
            if ui._chat_thinking or ui._xiangqi_thinking:
                return
            if phase == "start":
                ui.pet._animate("set_thinking")
            elif not self.thinking:
                ui.pet._animate("set_idle")
                if text:
                    ui._apply_chat_emotion(emotion or parse_reply(text, guess_emotion(text)).emotion)

        self.ui._main_call(change)

    def reset_animation(self):
        if self.thinking:
            self.thinking.clear()
            if not self.ui._chat_thinking and not self.ui._xiangqi_thinking:
                self.ui.pet._animate("set_idle")

    def transcribe(self, audio):
        import numpy as np

        asr = self.ui._main_call(lambda: self.ui._ensure_chat().asr)
        if asr is None:
            raise RuntimeError("请先开启本地语音输入")
        return asr.transcribe(np.frombuffer(audio, dtype="<i2").astype(np.float32) / 32768)

    def portrait(self):
        # 只取渲染器本身，不捕获桌面、输入框、气泡或其他窗口。
        from app.core.qt.qt_compat import QBuffer, QtCore, Qt

        def grab():
            view = getattr(self.ui.pet.renderer, "_webengine_view", None)
            if not view or not view.isVisible():
                return None
            return view.grab().toImage()

        # 只在 Qt 主线程取图。多个订阅共用一帧，缩放和透明图编码留在工作线程。
        with self._frame_lock:
            now = time.monotonic()
            if now - self.last_frame < 0.05:
                return self.frame
            image = self.ui._main_call(grab)
            self.frame = None
            self.last_frame = now
            if image is None or image.isNull():
                return None
            image = image.scaled(260, 260, Qt.AspectRatioMode.KeepAspectRatio,
                                 Qt.TransformationMode.SmoothTransformation)
            for fmt, quality in (("WEBP", 76), ("PNG", -1)):
                buf = QBuffer()
                buf.open(QtCore.QIODevice.OpenModeFlag.WriteOnly)
                if image.save(buf, fmt, quality):
                    self.frame = bytes(buf.data())
                    break
            return self.frame
