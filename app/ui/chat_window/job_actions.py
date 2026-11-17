"""User actions for background voice jobs."""
import threading

from .message import Message
from .utils import read_voice_job, voice_job_id, voice_job_path
from app.modules.voice.job_control import cancel_path, request_cancel


class VoiceJobActions:
    def _voice_job_display_status(self, name, result, status):
        if name not in {"mcp_voice_speak", "mcp_voice_sing"}:
            return status
        job = read_voice_job(voice_job_id(result))
        return {"cancelled": "cancel", "failed": "fail"}.get(job.get("state"), status)

    def _voice_job_controls(self, name, args, result):
        job_id = voice_job_id(result)
        if not job_id or name not in {"mcp_voice_speak", "mcp_voice_sing"}:
            return ""
        entries = getattr(self, "_voice_retry_entries", None)
        if entries is None:
            entries = self._voice_retry_entries = {}
        entries[job_id] = (name, args)
        state = read_voice_job(job_id).get("state")
        if state == "pending" and not cancel_path(voice_job_path(job_id)).exists():
            return f' <a href="#voice-cancel-{job_id}">取消合成</a>'
        if state in {"failed", "cancelled"}:
            return f' <a href="#voice-retry-{job_id}">重新合成</a>'
        return ""

    def _voice_job_action(self, action, job_id):
        entries = getattr(self, "_voice_retry_entries", {})
        if job_id not in entries:
            return
        if action == "cancel":
            try:
                request_cancel(voice_job_path(job_id))
                cancelled = getattr(self, "_voice_cancelled_jobs", set())
                cancelled.add(job_id)
                self._voice_cancelled_jobs = cancelled
                self._append_system_msg("已请求取消合成，正在停止后台任务。")
            except OSError as exc:
                self._append_system_msg(f"取消失败：{exc}")
            self._rebuild_chat_view_from_history()
        elif action == "retry" and self.registry:
            if read_voice_job(job_id).get("state") not in {"failed", "cancelled"}:
                return
            busy = getattr(self, "_voice_retry_busy", set())
            if job_id in busy:
                return
            busy.add(job_id)
            self._voice_retry_busy = busy
            name, args = entries[job_id]

            def run():
                try:
                    result = str(self.registry.execute(name, args))
                except Exception as exc:
                    result = f"重试失败：{exc}"
                self._voice_retry_ready.emit(job_id, result)

            threading.Thread(target=run, daemon=True).start()

    def _on_voice_retry_ready(self, job_id, result):
        self._voice_retry_busy.discard(job_id)
        name, args = self._voice_retry_entries[job_id]
        self._track_voice_job(name, args, result)
        msg = Message(role="assistant", content="", tools=[(name, args, result)])
        self._voice_arrived.append(msg)
        self._insert_message_before_anchor(msg)
