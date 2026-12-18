# -*- coding: utf-8 -*-
"""语音播放**幂等**：同一时间只响一条，连点不许叠音。

锁住 owner 实测的问题：点几次播放按钮就叠着响（好几条一起唱），
关掉聊天窗声音还在（播放进程没人收）。

规矩：
  · 再点同一条 = 先把上一条停掉，从头重放**一次**（不是叠一条新的）；
  · 点别的条   = 先停上一条，再放这一条；
  · 一个窗口只有一个播放器实例；
  · 关窗 / _stop_voice_playback() 一定把播放器停掉。

测试里用假播放器（_VOICE_PLAYER_FACTORY）—— 单元测试**不许真的放声音**。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

from app.core.qt.qt_compat import QApplication
app = QApplication.instance() or QApplication(sys.argv)

from app.core.configuration.config import CharacterConfig
from app.ui.chat_window import ChatWindow, _VoiceClipPlayer


@pytest.fixture(autouse=True)
def _no_asr_native_load(monkeypatch):
    """挡住 ASR 预热真加载 CTranslate2（Windows 上会崩进程）。"""
    from app.modules.voice import asr as asr_mod
    monkeypatch.setattr(asr_mod.SpeechRecognizer, "_get_model",
                        lambda self, *a, **k: None, raising=False)


@pytest.fixture(autouse=True)
def _no_real_recovery(monkeypatch):
    """造窗口时不扫真的 data/voice_out（本机有一堆旧任务），也不真放声音。"""
    monkeypatch.setattr(ChatWindow, "_VOICE_RECOVER_ENABLED", False)


class _SpyPlayer:
    """假播放器：只记账，不出声。

    overlaps 里只要有东西，就说明「上一条还没停就放了新的」= 叠音。
    """

    instances: list = []

    def __init__(self):
        self.played: list = []
        self.stops = 0
        self.active = None
        self.overlaps: list = []
        type(self).instances.append(self)

    def play(self, path, duration: float = 0.0) -> bool:
        if self.active is not None:
            self.overlaps.append(str(path))
        self.played.append(str(path))
        self.active = str(path)
        return True

    def stop(self) -> None:
        self.stops += 1
        self.active = None


@pytest.fixture
def spy(monkeypatch):
    """装上假播放器，清掉实例表。"""
    _SpyPlayer.instances = []
    monkeypatch.setattr(ChatWindow, "_VOICE_PLAYER_FACTORY", _SpyPlayer)
    return _SpyPlayer


def _cw() -> ChatWindow:
    llm_cfg = type("L", (), {"model": "test", "api_key": "test"})()
    return ChatWindow(llm_cfg, CharacterConfig(name="小汐", persona=""),
                       asr_enabled=False)


def _wav(tmp_path: Path, name: str) -> Path:
    p = tmp_path / name
    p.write_bytes(b"RIFF0000WAVEfmt ")
    return p


# ---------------------------------------------------------------------------
# 连点同一条 → 只响一条（先停后播），不许叠音
# ---------------------------------------------------------------------------

def test_double_click_same_clip_never_stacks(tmp_path, spy):
    """连点同一条两次 → 只有一个播放器实例在放，中间先 stop 过。"""
    wav = _wav(tmp_path, "sing_a.wav")
    cw = _cw()
    cw._play_voice_artifact(str(wav))
    cw._play_voice_artifact(str(wav))
    assert len(spy.instances) == 1, "连点两次却建了多个播放器：%d" % len(spy.instances)
    player = spy.instances[0]
    assert player.overlaps == [], "上一条没停就放新的（叠音）：%s" % player.overlaps
    assert player.played == [str(wav), str(wav)], player.played
    assert player.stops >= 1, "第二次点没有先停掉上一条"
    assert player.active == str(wav)
    # 「正在播放」的高亮只挂在这条上
    assert cw._voice_playing_key


def test_click_three_times_still_single_stream(tmp_path, spy):
    """连点三次也一样：始终只有一条在响。"""
    wav = _wav(tmp_path, "sing_a.wav")
    cw = _cw()
    for _ in range(3):
        cw._play_voice_artifact(str(wav))
    player = spy.instances[0]
    assert player.overlaps == []
    assert len(spy.instances) == 1


# ---------------------------------------------------------------------------
# 播 A 再播 B → A 被停掉
# ---------------------------------------------------------------------------

def test_play_b_stops_a(tmp_path, spy):
    """先播 A 再播 B：A 被停掉，只有 B 在响。"""
    a = _wav(tmp_path, "sing_a.wav")
    b = _wav(tmp_path, "sing_b.wav")
    cw = _cw()
    cw._play_voice_artifact(str(a))
    cw._play_voice_artifact(str(b))
    player = spy.instances[0]
    assert player.overlaps == [], "A 还在响就放了 B（叠音）：%s" % player.overlaps
    assert player.stops >= 1
    assert player.active == str(b), player.active
    assert cw._voice_player_path == str(b)


# ---------------------------------------------------------------------------
# 关窗 / 切条：播放器一定停掉（不泄漏进程）
# ---------------------------------------------------------------------------

def test_close_event_stops_playback(tmp_path, spy):
    """关窗时把正在放的声音停掉（不然窗口没了声音还在响）。"""
    from PyQt5.QtGui import QCloseEvent
    wav = _wav(tmp_path, "sing_a.wav")
    cw = _cw()
    cw._play_voice_artifact(str(wav))
    player = spy.instances[0]
    stops_before = player.stops
    cw.closeEvent(QCloseEvent())
    assert player.stops > stops_before, "关窗了播放器没停"
    assert player.active is None


def test_stop_voice_playback_is_safe_without_player():
    """还没点过播放就关窗：不许因为「没有播放器」抛异常。"""
    cw = _cw()
    assert cw._voice_player is None
    cw._stop_voice_playback()
    assert cw._voice_player_path == ""


def test_missing_file_never_touches_player(tmp_path, spy):
    """音频文件没了：只冒一句提示，不去动播放器（更不许放）。"""
    cw = _cw()
    cw._play_voice_artifact(str(tmp_path / "没有这个.wav"))
    assert spy.instances == []
    assert cw._voice_playing_key == ""


def test_player_backend_failure_keeps_chat_clean(tmp_path, monkeypatch):
    """播放器说放不出来 → 只提示，不写进聊天区。"""

    class _DeadPlayer(_SpyPlayer):
        def play(self, path, duration: float = 0.0) -> bool:
            return False

    _SpyPlayer.instances = []
    monkeypatch.setattr(ChatWindow, "_VOICE_PLAYER_FACTORY", _DeadPlayer)
    wav = _wav(tmp_path, "sing_a.wav")
    cw = _cw()
    before = cw.chat_view.toPlainText()
    cw._play_voice_artifact(str(wav))
    assert cw.chat_view.toPlainText() == before, "播放失败却改了聊天内容"
    assert cw._voice_player_path == ""


# ---------------------------------------------------------------------------
# 真播放器本体：stop() 真的收进程
# ---------------------------------------------------------------------------

class _FakeProc:
    """假的 ffplay 进程：记账 terminate / kill / wait。"""

    def __init__(self):
        self.terminated = 0
        self.killed = 0
        self.waited = 0
        self.running = True

    def poll(self):
        return None if self.running else 0

    def terminate(self):
        self.terminated += 1
        self.running = False

    def wait(self, timeout=None):
        self.waited += 1
        return 0

    def kill(self):
        self.killed += 1
        self.running = False


def test_real_player_stop_terminates_process():
    """_VoiceClipPlayer.stop() 必须真的把播放进程收掉（不泄漏）。"""
    player = _VoiceClipPlayer()
    proc = _FakeProc()
    player._proc = proc
    player.stop()
    assert proc.terminated == 1, "播放进程没被 terminate"
    assert player._proc is None


def test_voice_playing_hint_does_not_touch_chat(tmp_path, spy):
    """播放这两条路径都不许往聊天区写东西（主人的阅读不能被打断）。"""
    wav = _wav(tmp_path, "sing_a.wav")
    cw = _cw()
    before = cw.chat_view.toPlainText()
    cw._play_voice_artifact(str(wav))
    cw._play_voice_artifact(str(wav))
    assert cw.chat_view.toPlainText() == before


def test_finished_clip_releases_wake_pause(tmp_path, spy):
    cw = _cw()
    states = []
    cw.clip_playing.connect(states.append)
    cw._play_voice_artifact(str(_wav(tmp_path, "clip.wav")))
    spy.instances[0].still_playing = lambda: True
    cw._on_voice_play_finished()
    assert states == [True] and cw._voice_player_path
    spy.instances[0].still_playing = lambda: False
    cw._on_voice_play_finished()
    assert states == [True, False] and not cw._voice_player_path
    cw.close()
