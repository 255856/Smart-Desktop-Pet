"""麦克风由按键、免提对话或朗读独占。所有界面更新走 Qt 线程。"""
import time


class DesktopVoice:
    def _configure_wake(self):
        self._close_wake()
        action = self.tray.act_pause_wake
        enabled = bool(self._setting("wake_word_enabled", False))
        action.setEnabled(enabled)
        if not enabled or action.isChecked() is True or getattr(self, "_privacy", False):
            return
        if not self.cfg.character.voice_service_enabled or not self._setting("voice_input_enabled", False):
            self.tray.notify("语音唤醒已暂停", "需要同时启用语音服务和本地语音输入。")
            return
        from app.modules.voice.wake_word import WakeWordRecognizer, keywords
        try:
            words = keywords(self._setting("wake_words", "你好小汐，小汐"))
            cw = self._ensure_chat()
            if cw.asr is None:
                raise RuntimeError("需要安装语音识别组件。")
            wake = WakeWordRecognizer(self.root / "data" / "wake", words, cw.asr, self._audio_busy)
            self._wake = wake
            wake.failed.connect(self._wake_failed)
            wake.command.connect(self._wake_command)
            wake.status.connect(self._wake_status)
            if cw._generating or cw._mic_busy:
                wake.suspend()
            wake.thread.start()
        except Exception as exc:
            self._wake_failed(str(exc))

    def _clip_playing(self, playing):
        self._playing_clip = playing
        if not playing:
            self._echo_until = time.monotonic() + .45

    def _audio_busy(self):
        return (bool(getattr(self.tts, "busy", False)) or self._tts_talking
                or time.monotonic() < getattr(self, "_echo_until", 0)
                or getattr(self, "_playing_clip", False))

    def _close_wake(self):
        old = getattr(self, "_wake", None)
        self._wake = None
        self._hands_free = False
        if old:
            self.pet.set_listening_hint("")
            old.close()
            if getattr(self, "_wake_listening", False):
                self.pet.stop_streaming_bubble()
        self._wake_listening = False
        self._wake_follow = False
        self.tray.act_pause_wake.setText("暂停语音唤醒")
        self.tray.tray.setToolTip(self.tray.app_name)

    def _wake_failed(self, message):
        self._close_wake()
        self.tray.notify("语音唤醒未启动", str(message)[:140])
        self.tray.act_pause_wake.setText("唤醒不可用 · 点击暂停后可重试")

    def _wake_status(self, state):
        if not self._wake:
            return
        first = state == "listening" and not self._wake_listening and not self._wake_follow
        self._wake_follow = state == "follow"
        self._wake_listening = state in ("listening", "recognizing")
        if state == "listening":
            self._note_interaction()
            self._prepare_desktop_chat()
            self.pet.begin_reply()
            self.pet.reply_status("嗯？我在听")
            if first:
                self.pet._animate("trigger_scene", "voice_wake")
        elif state == "recognizing":
            if not self.pet._streaming_bubble:
                self.pet.begin_reply()
            self.pet.reply_status("正在辨认声音…")
        elif state in ("empty", "idle"):
            self.pet.stop_streaming_bubble()
        labels = {"ready": "等待唤醒词", "listening": "正在听", "recognizing": "本地识别中",
                  "follow": "可以继续说话", "empty": "没听清，请重新唤醒"}
        label = labels.get(state, "等待唤醒词")
        active = state in ("ready", "listening", "follow")
        prefix = " · 麦克风开启 · " if active else " · "
        self.tray.tray.setToolTip(self.tray.app_name + prefix + label)
        self.tray.act_pause_wake.setText("暂停唤醒 · " + label)
        self.pet.set_listening_hint(label if state == "follow" else "")

    def _wake_command(self, text):
        cw = self._chat_window
        if self._wake is None or cw is None or cw._generating or cw._mic_busy:
            return
        if self._audio_busy() or getattr(self, "_privacy", False):
            self._wake_listening = False
            self.pet.stop_streaming_bubble()
            self._resume_wake(False)
            return
        self._wake_listening = False
        self.pet.stop_streaming_bubble()
        self._hands_free = True
        cw._on_speech_text(text)
        if not cw._generating and self._hands_free:
            self._resume_wake(False)

    def _pause_wake(self):
        if getattr(self, "_wake", None):
            self._wake.suspend()
            self._wake_listening = False
            self.pet.set_listening_hint("")
            self.tray.tray.setToolTip(self.tray.app_name + " · 唤醒暂停")

    def _resume_wake(self, follow=False):
        if getattr(self, "_wake", None):
            self._wake.resume(follow)
        self._hands_free = False
