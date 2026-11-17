"""计算工具的数值正确性和执行边界。"""
import pytest

from app.agents.tools._math import _calc, _convert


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
