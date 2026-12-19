"""桌宠端适配器。Qt 窗口、动画、角色帧均由主线程访问。"""

from __future__ import annotations

import time

from .service import APPS, GROUPS, REVIEW


class DesktopBridge:
    def __init__(self, ui):
        self.ui = ui
        self.last_frame = 0
        self.frame = None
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

        options = service._device(device)["options"]
        allowed = set().union(*(GROUPS.get(key, set()) for key in options))

        def create():
            reg = ToolRegistry()
            brain = self.ui.brain
            if brain.cfg.brain.tools_enabled:
                for name in sorted(allowed):
                    tool = brain.tool_registry.get(name)
                    if tool:
                        reg.register(tool)
            reg.seal_baseline()
            prompt = (
                brain.cfg.character.persona + "\n主人正在手机上与你对话。只使用以下可用工具，"
                "其他操作请明确说明未授权。等待实际回执，拒绝或结果未知时不得重试。\n"
                + (", ".join(reg.names()) or "仅聊天，无工具")
            )
            if "mail" in options:
                prompt += "\n发信先用 lookup_email 核对收件人，回复先用 search_mail 核对原信。"
            if "desktop" in options:
                prompt += "\n只可打开以下应用，禁止传入路径。" + "、".join(sorted(APPS))
                prompt += "\n桌面操作支持 observe、search、wait、click、input，每批先让主人核对。"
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
            gate.confirm_always = REVIEW
            agent.on_confirm_needed(lambda call_id, name, args: service.confirm(device, name, args))
            return agent

        return self.ui._main_call(create)

    def history(self):
        def read():
            cw = self.ui._ensure_chat()
            return [
                {"role": msg.role, "content": msg.content[:16000]}
                for msg in cw.history[cw._ctx_start :][-20:]
                if msg.role in ("user", "assistant") and msg.content
            ]

        return self.ui._main_call(read)

    def publish(self, question, answer, can_share):
        from app.ui.chat_window.message import Message
        from app.core.qt.qt_compat import QTimer
        from app.modules.voice.character import parse_reply

        def append():
            if not can_share():
                return
            cw = self.ui._ensure_chat()
            if cw._generating:
                QTimer.singleShot(400, append)
                return
            for role, text in (("user", question), ("assistant", parse_reply(answer).text or answer)):
                msg = Message(role=role, content=text)
                cw._record_chat_message(msg)
                cw.chat_store.add(role, text)
                cw._render_message(msg)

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
            if time.monotonic() - self.last_frame < 0.24:
                return self.frame
            image = view.grab().scaled(260, 260, Qt.AspectRatioMode.KeepAspectRatio)
            buf = QBuffer()
            buf.open(QtCore.QIODevice.OpenModeFlag.WriteOnly)
            self.frame = bytes(buf.data()) if image.save(buf, "PNG") else None
            self.last_frame = time.monotonic()
            return self.frame

        return self.ui._main_call(grab)
