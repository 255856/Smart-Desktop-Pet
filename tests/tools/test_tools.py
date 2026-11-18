"""按功能合并的回归用例。"""
from __future__ import annotations

import pytest
from app.agents.tools import ToolRegistry, Tool
from typing import Optional
from app.agents.tools._decorator import _function_to_json_schema
from app.agents.tools import _timer, _tts_mute
from app.agents.tools._math import _calc, _convert


class TestToolRegistry:
    def test_register_and_names(self):
        reg = ToolRegistry()
        reg.register(Tool(name="test", description="test", parameters={}, fn=lambda: "ok"))
        assert "test" in reg.names()

    def test_execute_unknown(self):
        reg = ToolRegistry()
        result = reg.execute("unknown", "{}")
        assert "错误" in result

    def test_execute_invalid_json(self):
        reg = ToolRegistry()
        reg.register(Tool(name="test", description="test", parameters={}, fn=lambda: "ok"))
        result = reg.execute("test", "invalid json")
        assert "错误" in result

    def test_execute_success(self):
        reg = ToolRegistry()
        reg.register(Tool(name="test", description="test", parameters={}, fn=lambda: "ok"))
        result = reg.execute("test", "{}")
        assert result == "ok"

    def test_to_openai(self):
        reg = ToolRegistry()
        reg.register(Tool(name="test", description="test",
                         parameters={"type": "object", "properties": {}},
                         fn=lambda: "ok"))
        tools = reg.to_openai()
        assert len(tools) == 1
        assert tools[0]["function"]["name"] == "test"


class TestFrameOriginal:
    """验证 Frame.original 属性修复了 crash.log 中的 AttributeError。"""

    def test_frame_has_original(self):
        """Frame 有 original 字段，默认为 None，可赋值。"""
        from app.infra.rendering.animations import Frame
        sentinel = object()  # 用普通对象代替 QPixmap（无需 QApplication）
        f = Frame(pixmap=sentinel, duration_ms=100, original=sentinel)
        assert f.original is not None
        assert f.original is sentinel

    def test_frame_original_default_none(self):
        """不传 original 时默认为 None（向后兼容）。"""
        from app.infra.rendering.animations import Frame
        sentinel = object()
        f = Frame(pixmap=sentinel, duration_ms=100)
        assert f.original is None


def test_deferred_annotations_and_optional_containers():
    def sample(action: str, count: int, enabled: bool = True,
               args: Optional[dict] = None, rows: list[list[int]] | None = None,
               labels: list = None):
        pass

    schema = _function_to_json_schema(sample)
    props = schema['properties']
    assert props['action']['type'] == 'string'
    assert props['count']['type'] == 'integer'
    assert props['enabled'] == {'type': 'boolean', 'default': True}
    assert props['args']['type'] == 'object'
    assert props['rows'] == {'type': 'array', 'items': {
        'type': 'array', 'items': {'type': 'integer'}}}
    assert props['labels'] == {'type': 'array', 'items': {'type': 'string'}}
    assert schema['required'] == ['action', 'count']


def test_unannotated_required_parameter_stays_required():
    def sample(value, fallback='default'):
        pass

    schema = _function_to_json_schema(sample)
    assert schema['required'] == ['value']
    assert schema['properties']['fallback']['default'] == 'default'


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


@pytest.mark.parametrize("expression, expected", [
    ("2 + 3 * 4", "14"), ("sqrt(144)", "12.0"),
    ("sin(pi / 2)", "1.0"), ("2^8", "256"),
    ("round(1.2345, 2)", "1.23"), ("pow(2, 10)", "1024"),
    ("pow(2, 10, 7)", "2"), ("-4 // 3", "-2"),
])
def test_supported_math(expression, expected):
    assert _calc(expression).split(" = ")[1] == expected


@pytest.mark.parametrize("expression", [
    "().__class__", "pi.__class__", "sqrt.__globals__", "__import__(os)",
    "9**9**9", "pow(9, 999999999)", "1e309", "(-1)**0.5", "True", "[1, 2]",
    "1+" * 300 + "1", "(1+" * 60 + "1" + ")" * 60,
])
def test_invalid_or_unbounded_math_is_rejected(expression):
    assert _calc(expression).startswith("计算错误")


@pytest.mark.parametrize("value, source, target, expected", [
    (5, "mm", "in", 0.1969), (1, "cm", "inch", 0.3937),
    (1, "米", "in", 39.3701), (1, "in", "mm", 25.4),
    (100, "F", "K", 310.93), (0, "C", "F", 32),
    (1, "oz", "g", 28.3495), (1, "kg", "oz", 35.2740),
    (36, "km/h", "m/s", 10), (1, "mph", "km/h", 1.6093),
])
def test_unit_reference_values(value, source, target, expected):
    result = _convert(value, source, target)
    actual = float(result.split(" = ")[1].split()[0])
    assert actual == pytest.approx(expected, abs=0.0001)


@pytest.mark.parametrize("source, target", [("C", "m"), ("foo", "K"), ("kg", "km/h")])
def test_cross_dimension_conversion_is_rejected(source, target):
    assert _convert(1, source, target).startswith("错误")
