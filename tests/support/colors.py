"""界面用例共用的 WCAG 对比度计算。"""

def _srgb_luminance(color: str) -> float:
    """WCAG 相对亮度。"""
    text = color.lstrip("#")
    channels = []
    for part in (text[0:2], text[2:4], text[4:6]):
        c = int(part, 16) / 255.0
        channels.append(c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4)
    return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]


def _contrast_ratio(fg: str, bg: str) -> float:
    """WCAG 对比度（前景 fg 压背景 bg）。"""
    a, b = _srgb_luminance(fg), _srgb_luminance(bg)
    hi, lo = max(a, b), min(a, b)
    return (hi + 0.05) / (lo + 0.05)
