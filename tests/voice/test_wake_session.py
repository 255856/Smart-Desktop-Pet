"""只使用内存音频，不连接麦克风或聊天模型。"""
from contextlib import contextmanager
from types import SimpleNamespace
import numpy as np
import pytest

from app.modules.voice import wake_word as w


def test_wake_defaults_and_restricted_vocabulary():
    from app.core.configuration.pet_settings import setting_defaults
    defaults = setting_defaults()
    assert defaults["wake_word_enabled"] is False
    assert w.keywords("你好小汐，小汐 小汐") == ["你好小汐", "小汐"]
    for bad in ("", "hey", "小", "小汐@指令", "你我他" * 4):
        with pytest.raises(ValueError):
            w.keywords(bad)


def test_timeout_and_silence_boundaries():
    end = w.Endpoint(8)
    assert not any(end.tick(False) for _ in range(83))
    assert end.tick(False) == "expired"
    end = w.Endpoint(10)
    assert not any(end.tick(False) for _ in range(100))
    assert not end.tick(True)
    assert not any(end.tick(False) for _ in range(8))
    assert end.tick(False) == "recognize"
    end = w.Endpoint(8)
    for _ in range(312):
        assert not end.tick(True)
    assert end.tick(True) == "recognize"


def test_stop_cancels_queued_commands(qapp):
    wake = w.WakeWordRecognizer(None, ["小汐"], None, lambda: False)
    sent = []
    wake.command.connect(sent.append)
    wake.suspend()
    wake._dispatch(0, "text", "过期")
    wake.resume(True)
    wake._dispatch(2, "text", "有效")
    wake.close()
    wake._dispatch(2, "text", "过期")
    assert sent == ["有效"]


def test_one_utterance_carries_tail_and_closes_device(qapp, monkeypatch):
    opened = []
    @contextmanager
    def mic(size):
        opened.append(True)
        try:
            yield SimpleNamespace(read=lambda n: (np.ones(n, dtype="float32"), False))
        finally:
            opened.clear()
    monkeypatch.setattr(w, "microphone", mic)
    wake = w.WakeWordRecognizer(None, ["小汐"], None, lambda: False)
    wake.spotter = SimpleNamespace(reset=lambda: None, feed=lambda x: .2)
    seen = iter([1.] + [0.] * 12)
    wake.vad = lambda x: np.array([next(seen)])
    assert wake._listen(0).size == 11 * w.BLOCK
    assert not opened
    wake.playback_busy = lambda: True
    assert wake._listen(0) is None
    assert not opened


def test_chinese_wake_above_speech(qapp):
    pytest.importorskip("pypinyin")
    assert w.keyword_line("你好小汐") == "n ǐ h ǎo x iǎo x ī @你好小汐"
    assert w.command_only("你好小西，设置闹钟。", ["小汐", "你好小汐"]) == "设置闹钟"
    assert w.command_only("小溪。", ["小汐"]) == ""
    assert w.command_only("查一下小溪", ["小汐"]) == "查一下小溪"


def test_keyword_and_timestamps_are_read_together():
    spotter = w.Spotter.__new__(w.Spotter)
    spotter.elapsed = 1.0
    spotter.stream = SimpleNamespace(accept_waveform=lambda *_: None)
    results = iter([SimpleNamespace(keyword="小汐", timestamps=[.2, .6])])
    spotter.engine = SimpleNamespace(
        is_ready=lambda _: True, decode_stream=lambda _: None,
        keyword_spotter=SimpleNamespace(get_result=lambda _: next(results)))
    seconds = spotter.feed(np.zeros(w.BLOCK, dtype="float32"))
    assert spotter.last_keyword == "小汐"
    assert seconds == pytest.approx(1. + w.STEP - .6 - .12)


def test_paused_wake_never_opens_device(qapp, monkeypatch):
    monkeypatch.setattr(w, "microphone", lambda _: pytest.fail("不应访问设备"))
    wake = w.WakeWordRecognizer(None, ["小汐"], None, lambda: False)
    wake.spotter = SimpleNamespace(reset=lambda: None)
    wake.suspend()
    assert wake._listen(0) is None
    wake.close()
