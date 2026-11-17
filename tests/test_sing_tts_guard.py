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
    from app.infra.mcp import voice_server as vs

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


def test_sing_does_not_block_on_the_self_check(qapp, tmp_path, monkeypatch):
    """自检在**后台线程**里跑：既不挡着这次合成，也不中途被砍。

    中途砍掉自检进程（import torch 砍在半路）会留下坏掉的 CUDA 上下文，
    后面真正的合成就会卡在 CUDA 初始化上。
    """
    from app.infra.mcp import voice_server as vs

    seen = []

    def _fake_check(cfg, timeout=60.0):
        seen.append(timeout)
        return True, "ok"

    monkeypatch.setattr(vs, "_check_rvc_python", _fake_check)
    monkeypatch.setattr(vs, "_ensure_tts_running",
                        lambda *a, **k: (False, "GPT-SoVITS 服务没启动"))
    out = Path(str(tmp_path)) / "x.wav"
    vs._sing_worker(vs._cfg(), "测试", out, 0.92, 0, 329.63)
    # 后台自检用**宽松**的上限（让它自己跑完，别砍在 import 中间）
    assert seen, "自检应该在后台跑起来"
    assert seen[0] >= 120, seen
