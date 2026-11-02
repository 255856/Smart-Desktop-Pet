# -*- coding: utf-8 -*-
"""唱歌前先探 TTS：GPT-SoVITS 没起时说清楚是哪个服务。"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def test_sing_reports_tts_offline_clearly(qapp, tmp_path, monkeypatch):
    """TTS 不在线 → 明确说「GPT-SoVITS 服务没启动」，别报「RVC 返回码 1」。"""
    from app.mcp import voice_server as vs

    monkeypatch.setattr(vs, "_check_rvc_python", lambda *a, **k: (True, "ok"))
    monkeypatch.setattr(vs, "_ensure_tts_running", lambda *a, **k: (False, "GPT-SoVITS 服务没启动"))
    called = []
    monkeypatch.setattr(vs, "_run_proc", lambda *a, **k: called.append(a) or (0, "", ""))
    out = Path(str(tmp_path)) / "x.wav"
    ok, info = vs._sing_worker(vs._cfg(), "测试", out, 0.92, 0, 329.63)
    assert ok is False
    err = str(info.get("error") or "")
    assert "GPT-SoVITS" in err, err
    assert "没启动" in err, err
    assert not called, "TTS 不在线时不该继续跑 RVC"


def test_sing_passes_configured_timeout_to_self_check(qapp, tmp_path, monkeypatch):
    """自检**不能**用长超时 —— 机器忙时它能把整个唱歌请求卡死。"""
    from app.mcp import voice_server as vs

    seen = {}

    def _fake_check(cfg, timeout=60.0):
        seen["timeout"] = timeout
        return True, "ok"

    monkeypatch.setattr(vs, "_check_rvc_python", _fake_check)
    monkeypatch.setattr(vs, "_ensure_tts_running", lambda *a, **k: (False, "GPT-SoVITS 服务没启动"))
    out = Path(str(tmp_path)) / "x.wav"
    vs._sing_worker(vs._cfg(), "测试", out, 0.92, 0, 329.63)
    # 自检**只等 8 秒**（机器忙时它能卡到 180 秒 → 把整个请求拒掉）
    assert seen.get("timeout", 999) <= 15, seen
