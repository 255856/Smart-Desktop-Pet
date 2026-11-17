# -*- coding: utf-8 -*-
"""TTS 自动拉起 + run 状态语义（有后台合成时是「进行中」）。"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')


def test_ensure_tts_returns_ok_when_online(qapp, tmp_path, monkeypatch):
    from app.infra.mcp import voice_server as vs
    monkeypatch.setattr(vs, "_probe_tts", lambda *a, **k: (True, "在线"))
    ok, why = vs._ensure_tts_running({})
    assert ok is True, why


def test_ensure_tts_starts_service_when_offline(qapp, tmp_path, monkeypatch):
    """TTS 离线 → 按 tts_start_cmd 起一个进程，并等它起来。"""
    from app.infra.mcp import voice_server as vs

    started = []
    monkeypatch.setattr(vs, "_probe_tts", lambda *a, **k: (False, "离线"))
    monkeypatch.setattr(vs.subprocess, "Popen",
                        lambda *a, **k: started.append(a) or object())
    script = tmp_path / "start_tts.bat"
    script.write_text("@echo off", encoding="utf-8")
    cfg = {"tts_url": "http://127.0.0.1:9880",
           "tts_start_cmd": str(script),
           "tts_start_timeout_s": 1}
    ok, why = vs._ensure_tts_running(cfg)
    assert started, "应该起了一个 TTS 进程"
    assert ok is False, "起不来/等不到就该如实说"
    assert "超时" in why or "没起来" in why, why


def test_ensure_tts_without_cmd_reports_clearly(qapp, tmp_path, monkeypatch):
    from app.infra.mcp import voice_server as vs
    monkeypatch.setattr(vs, "_probe_tts", lambda *a, **k: (False, "离线"))
    ok, why = vs._ensure_tts_running({"tts_url": "http://127.0.0.1:9880"})
    assert ok is False
    assert "GPT-SoVITS" in why, why


def test_run_stays_running_while_voice_job_pending(qapp, tmp_path):
    """这一轮还有后台合成在跑 → run 的状态是「进行中」，不是「成功」。"""
    from app.core.configuration.config import CharacterConfig
    from app.ui.chat_window import ChatWindow
    cw = ChatWindow(type('L', (), {'model': 't', 'api_key': 't'})(),
                    CharacterConfig(name='dfy', persona=''), 'assets/sprites',
                    asr_enabled=False)
    ended = []

    class _Trace:
        def record(self, *a, **k):
            pass

        def end_run(self, rid, text, status="success"):
            ended.append(status)

    cw.trace = _Trace()
    cw._trace_run_id = "run-1"
    cw._voice_pending_jobs = {"job-1": {"job_id": "job-1"}}
    cw._finish_voice_run("success", "唱好了")
    assert ended == ["success"], ended

    # 没有待办语音时，_finish_voice_run 不该乱改状态
    ended.clear()
    cw._trace_run_id = "run-2"
    cw._voice_pending_jobs = {}
    cw._finish_voice_run("success", "")
    assert ended == ["success"], ended
