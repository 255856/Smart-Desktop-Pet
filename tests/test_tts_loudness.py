"""真实语音中较高的波峰不能在 RMS 增益时被削顶。"""
import wave

import numpy as np

from app.modules.voice.voice import _normalize_wav_loudness


def test_loudness_gain_respects_peak_and_is_idempotent(tmp_path):
    path = tmp_path / 'speech.wav'
    samples = np.tile(np.array([300, -300, 300, -300], dtype=np.int16), 8000)
    samples[100] = 16000
    samples[200] = -16000
    with wave.open(str(path), 'wb') as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(32000)
        wav.writeframes(samples.tobytes())

    _normalize_wav_loudness(path)
    with wave.open(str(path), 'rb') as wav:
        actual = np.frombuffer(wav.readframes(wav.getnframes()), dtype=np.int16)
        assert wav.getframerate() == 32000
    assert np.abs(actual.astype(float)).max() <= 32768 * 0.951
    assert np.abs(actual.astype(float)).max() > 16000
    assert abs(actual[0] / samples[0] - actual[100] / samples[100]) < 1 / samples[0]
    first = path.read_bytes()
    _normalize_wav_loudness(path)
    assert path.read_bytes() == first
