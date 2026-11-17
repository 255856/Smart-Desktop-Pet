"""无效数值不能创建计时线程或破坏静音状态。"""
import pytest

from app.agents.tools import _timer, _tts_mute
from app.agents.tools._core import ToolRegistry


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf"), "NaN"])
@pytest.mark.parametrize("registered", [False, True])
def test_nonfinite_countdown_is_rejected(value, registered, monkeypatch):
    created = []
    monkeypatch.setattr(_timer, "_add_countdown", lambda *args: created.append(args))
    if registered:
        registry = ToolRegistry()
        _timer.register(registry)
        call = registry.get("countdown").fn
    else:
        call = _timer.countdown
    assert call(value).startswith("错误")
    assert not created


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf"), "NaN"])
@pytest.mark.parametrize("entry", ["direct", "registered", "threadsafe"])
def test_nonfinite_mute_preserves_existing_state(value, entry, monkeypatch):
    monkeypatch.setattr(_tts_mute, "_mute_until_ts", 123.0)
    if entry == "registered":
        registry = ToolRegistry()
        _tts_mute.register(registry)
        call = registry.get("set_tts_mute_until").fn
    elif entry == "threadsafe":
        call = _tts_mute.set_tts_mute_until_threadsafe
    else:
        call = _tts_mute.set_tts_mute_until
    assert call(value).startswith("错误")
    assert _tts_mute._mute_until_ts == 123.0


def test_threadsafe_mute_does_not_call_ui_hook(monkeypatch):
    called = []
    monkeypatch.setattr(_tts_mute, "_mute_until_ts", 0.0)
    monkeypatch.setattr(_tts_mute, "_mute_hook", called.append)
    assert "已静音" in _tts_mute.set_tts_mute_until_threadsafe(1)
    assert not called
    _tts_mute.set_tts_mute_until(1)
    assert called == [True]
