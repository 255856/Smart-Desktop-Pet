"""Normalization at the model and memory boundaries."""


def usage_int(value) -> int:
    try:
        if isinstance(value, (bool, int, float)):
            return int(value)
        if isinstance(value, str):
            return int(float(value.strip()))
    except (ValueError, TypeError, OverflowError):
        pass
    return 0


def clamp_affect(value, default: float = 0.0) -> float:
    try:
        value = float(value)
    except (ValueError, TypeError):
        return default
    if value != value:
        return default
    return max(-1.0, min(1.0, value))
