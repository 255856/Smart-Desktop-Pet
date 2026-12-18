"""ASR 模块单元测试（不依赖真实麦克风）。"""
import pytest
from app.modules.voice.asr import asr_available


class TestASR:
    def test_asr_available(self):
        """检查 ASR 可用性检测（不要求一定可用）"""
        available = asr_available()
        assert isinstance(available, bool)


def test_asr_cancel_discards_queued_text(qapp):
    from app.modules.voice.asr import SpeechRecognizer
    recognizer = SpeechRecognizer()
    recognizer.service_enabled_fn = lambda: True
    results = []
    recognizer.text_ready.connect(results.append)
    recognizer.cancel_recording()
    recognizer._deliver(0, "done", "旧的命令")
    recognizer._deliver(1, "done", "新的命令")
    assert results == ["新的命令"]


def test_interrupt_clears_playback_without_disabling_tts(tmp_path):
    from app.modules.voice.voice import TTS
    from unittest.mock import Mock
    engine = TTS(cache_dir=tmp_path)
    engine._playing_process = Mock()
    engine._playing_process.poll.return_value = None
    engine._worker_state.epoch = engine._epoch
    engine._enqueue_speak("不再播放", None)
    engine.interrupt()
    engine._playing_process.terminate.assert_called_once()
    assert not engine.busy and engine.enabled
    assert engine._interrupted()
