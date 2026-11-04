"""数学 / 单位换算 / 日期工具。"""
from __future__ import annotations

import datetime as dt
import ast
import json
import math
import operator

from ._core import ToolRegistry
from ._decorator import tool


def _calc(expression: str) -> str:
    """安全计算数学表达式。支持 + - * / ( ) . ** sqrt sin cos tan log。"""
    allowed = {
        "sqrt": math.sqrt, "sin": math.sin, "cos": math.cos,
        "tan": math.tan, "log": math.log, "log10": math.log10,
        "pi": math.pi, "e": math.e, "abs": abs, "round": round,
        "pow": _bounded_pow,
    }
    try:
        if not isinstance(expression, str) or len(expression) > 512:
            raise ValueError("表达式最长 512 字符")
        tree = ast.parse(expression.replace("^", "**").strip(), mode="eval")
        if sum(1 for _ in ast.walk(tree)) > 100:
            raise ValueError("表达式过于复杂")
        operations = {
            ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
            ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv,
            ast.Mod: operator.mod, ast.Pow: _bounded_pow,
        }

        def evaluate(node):
            if isinstance(node, ast.Constant) and type(node.value) in (int, float):
                result = node.value
            elif isinstance(node, ast.Name) and node.id in ("pi", "e"):
                result = allowed[node.id]
            elif isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
                result = evaluate(node.operand)
                if isinstance(node.op, ast.USub):
                    result = -result
            elif isinstance(node, ast.BinOp) and type(node.op) in operations:
                result = operations[type(node.op)](evaluate(node.left), evaluate(node.right))
            elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                  and callable(allowed.get(node.func.id)) and not node.keywords):
                result = allowed[node.func.id](*(evaluate(arg) for arg in node.args))
            else:
                raise ValueError("仅支持数值、数学运算和已列出的函数")
            if (type(result) not in (int, float)
                    or isinstance(result, int) and result.bit_length() > 4096
                    or isinstance(result, float) and not math.isfinite(result)):
                raise ValueError("计算结果超出范围")
            return result

        result = evaluate(tree.body)
        return f"{expression} = {result}"
    except Exception as e:  # noqa: BLE001
        return f"计算错误：{e}"


def _bounded_pow(base, exponent, modulus=None):
    if abs(exponent) > 1000:
        raise ValueError("指数绝对值不能超过 1000")
    if modulus is None:
        return pow(base, exponent)
    return pow(base, exponent, modulus)


_UNIT_GROUPS = (
    ("length", (
        (0.001, 0, ("mm", "毫米")), (0.01, 0, ("cm", "厘米")),
        (1, 0, ("m", "米")), (0.3048, 0, ("ft", "feet", "英尺")),
        (0.0254, 0, ("inch", "in", "inches", "英寸")),
    )),
    ("mass", (
        (1, 0, ("kg", "公斤", "千克")), (0.001, 0, ("g", "克")),
        (0.45359237, 0, ("lb", "lbs", "pound", "磅")),
        (0.028349523125, 0, ("oz", "盎司")),
    )),
    ("speed", (
        (1 / 3.6, 0, ("km/h", "kmh", "公里每小时")),
        (1, 0, ("m/s", "mps", "米每秒")),
        (0.44704, 0, ("mph", "mi/h", "英里每小时")),
    )),
    ("temperature", (
        (1, 273.15, ("c", "celsius", "摄氏")),
        (5 / 9, 273.15 - 32 * 5 / 9, ("f", "fahrenheit", "华氏")),
        (1, 0, ("k", "kelvin", "开尔文")),
    )),
)
_UNITS = {
    alias: (group, scale, offset)
    for group, units in _UNIT_GROUPS
    for scale, offset, aliases in units
    for alias in aliases
}


def _convert(value: float, from_unit: str, to_unit: str) -> str:
    """按统一量纲和基准单位换算长度、重量、温度及速度。"""
    try:
        u, t = from_unit.lower().strip(), to_unit.lower().strip()
        amount = float(value)
        if not math.isfinite(amount):
            raise ValueError("数值必须是有限数字")
        if u not in _UNITS or t not in _UNITS or _UNITS[u][0] != _UNITS[t][0]:
            return (f"错误：不支持的换算：{from_unit} → {to_unit}。"
                    "支持：长度(mm/cm/m/ft/inch)、重量(kg/g/lb/oz)、"
                    "温度(C/F/K)、速度(km/h/m/s/mph)")
        group, scale, offset = _UNITS[u]
        _, target_scale, target_offset = _UNITS[t]
        result = (amount * scale + offset - target_offset) / target_scale
        if not math.isfinite(result):
            raise ValueError("换算结果超出范围")
        precision = 2 if group == "temperature" else 6 if t in ("m", "米") else 4
        return f"{value} {from_unit} = {result:.{precision}f} {to_unit}"
    except (TypeError, ValueError, AttributeError) as exc:
        return f"错误：无法换算：{exc}"


def _date_info(date_str: str = "") -> str:
    """获取日期信息：公历、农历、星期、生肖、节日。"""
    target = dt.datetime.now() if not date_str else None
    if date_str:
        for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y%m%d"):
            try:
                target = dt.datetime.strptime(date_str.strip(), fmt)
                break
            except ValueError:
                continue
        if target is None:
            return f"无法解析日期：{date_str}，支持格式：2026-01-15、2026/01/15、20260115"

    wd = "一二三四五六日"[target.weekday()]
    info = {
        "date": target.strftime("%Y-%m-%d"),
        "weekday": f"星期{wd}",
        "day_of_year": target.timetuple().tm_yday,
    }
    try:
        from lunardate import LunarDate
        lunar = LunarDate.fromSolarDate(target.year, target.month, target.day)
        info["lunar"] = {
            "lunar_year": lunar.year,
            "lunar_month": lunar.month,
            "lunar_day": lunar.day,
            "is_leap_month": lunar.isLeapMonth,
        }
    except ImportError:
        info["lunar"] = "未安装 lunardate（pip install lunardate）"

    zodiac_zh = ["鼠", "牛", "虎", "兔", "龙", "蛇", "马", "羊", "猴", "鸡", "狗", "猪"]
    zodiac_en = ["Rat", "Ox", "Tiger", "Rabbit", "Dragon", "Snake",
                 "Horse", "Goat", "Monkey", "Rooster", "Dog", "Pig"]
    idx = (target.year - 4) % 12
    info["zodiac"] = f"{zodiac_zh[idx]}（{zodiac_en[idx]}）"

    constellation = "摩羯座"
    md = (target.month, target.day)
    if md >= (1, 20) and md < (2, 19): constellation = "水瓶座"
    elif md >= (2, 19) and md < (3, 21): constellation = "双鱼座"
    elif md >= (3, 21) and md < (4, 20): constellation = "白羊座"
    elif md >= (4, 20) and md < (5, 21): constellation = "金牛座"
    elif md >= (5, 21) and md < (6, 22): constellation = "双子座"
    elif md >= (6, 22) and md < (7, 23): constellation = "巨蟹座"
    elif md >= (7, 23) and md < (8, 23): constellation = "狮子座"
    elif md >= (8, 23) and md < (9, 23): constellation = "处女座"
    elif md >= (9, 23) and md < (10, 24): constellation = "天秤座"
    elif md >= (10, 24) and md < (11, 23): constellation = "天蝎座"
    elif md >= (11, 23) and md < (12, 22): constellation = "射手座"
    info["constellation"] = constellation

    return json.dumps(info, ensure_ascii=False)


def register(reg: ToolRegistry) -> None:
    """注册数学 / 单位换算 / 日期信息三类工具。"""

    @tool(
        description="安全计算数学表达式。支持 + - * / ( ) 以及 sqrt/sin/cos/tan/log/pi/e。",
        parameters={
            "type": "object",
            "properties": {"expression": {"type": "string", "description": "数学表达式，如 '2+3*4' 或 'sqrt(144)'"}},
            "required": ["expression"],
        },
    )
    def calculate(expression: str) -> str:
        return _calc(expression)

    @tool(
        description="单位换算。支持长度(cm/m/ft/inch)、重量(kg/g/lb/oz)、温度(C/F/K)、速度(km/h/m/s/mph)。",
        parameters={
            "type": "object",
            "properties": {
                "value": {"type": "number", "description": "数值"},
                "from_unit": {"type": "string", "description": "源单位，如 'kg'、'c'、'km/h'"},
                "to_unit": {"type": "string", "description": "目标单位，如 'lb'、'f'、'mph'"},
            },
            "required": ["value", "from_unit", "to_unit"],
        },
    )
    def convert_units(value: float, from_unit: str, to_unit: str) -> str:
        return _convert(value, from_unit, to_unit)

    @tool(
        description="获取日期信息：公历、农历、星期、生肖、星座、节日。date_str 为空则查今天。",
        parameters={
            "type": "object",
            "properties": {"date_str": {"type": "string", "description": "日期，如 '2026-01-15'，为空则查今天"}},
        },
    )
    def date_info(date_str: str = "") -> str:
        return _date_info(date_str)

    reg.register(calculate)
    reg.register(convert_units)
    reg.register(date_info)


__all__ = ["register"]
