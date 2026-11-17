import json
import time

from app.core.qt.qt_compat import QApplication, QUrl
from app.agents.tools import ToolRegistry, Tool
from tests.test_voice_job_recovery_ui import _cw, _patch_voice_out, _write_job, _job


def test_cancelled_job_never_pushes_audio_and_can_be_retried(tmp_path, monkeypatch):
    out = _patch_voice_out(monkeypatch, tmp_path)
    cw = _cw()
    job_id = "speak_cancel_action"
    _write_job(out, job_id, _job(job_id, "pending"))
    result = "任务号：" + job_id
    cw._track_voice_job("mcp_voice_speak", "{}", result)
    html = cw._tool_steps_html([("mcp_voice_speak", "{}", result)], msg_id=11)
    assert "取消合成" in html
    cw._on_chat_anchor_clicked(QUrl("#voice-cancel-" + job_id))
    assert (out / (job_id + ".voicejob.json.cancel")).is_file()
    audio = out / "late.wav"
    audio.write_bytes(b"late audio")
    _write_job(out, job_id, _job(job_id, "done", path=str(audio)))
    cw._check_voice_jobs()
    assert not any(msg.tools for msg in cw._voice_arrived)
    _write_job(out, job_id, _job(job_id, "cancelled"))
    assert "重新合成" in cw._tool_steps_html([("mcp_voice_speak", "{}", result)])
    called = []
    registry = ToolRegistry()
    def speak():
        called.append(True)
        _write_job(out, "new_job", _job("new_job", "pending"))
        return "任务号：new_job"
    registry.register(Tool(name="mcp_voice_speak", description="test", parameters={}, fn=speak))
    cw.registry = registry
    cw._on_chat_anchor_clicked(QUrl("#voice-retry-" + job_id))
    deadline = time.monotonic() + 3
    while "new_job" not in cw._voice_pending_jobs and time.monotonic() < deadline:
        QApplication.processEvents()
        time.sleep(0.01)
    assert called == [True]
    assert "new_job" in cw._voice_pending_jobs
    cw._voice_job_timer.stop()
    cw.close()
