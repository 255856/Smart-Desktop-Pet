"""Web 与桌面窗口共用的界面配色。"""
from __future__ import annotations

LIGHT = {
    "bg": "#F6F3EE", "card": "#FFFEFB", "surface": "#FFFEFB",
    "surface-sunken": "#EFEAE3", "surface-hover": "#F4EFE9",
    "card-border": "#E4DDD5", "border": "#D8CEC4", "line": "#EBE5DE",
    "text": "#302E2D", "text-strong": "#302E2D", "sub": "#716A65",
    "faint": "#80756E", "accent": "#9D4C63", "accent-d": "#853D52",
    "accent-bg": "#F2E4E7", "accent-lt": "#C792A2",
    "green": "#367565", "green-bg": "#E7F1EB",
    "red": "#B34248", "red-bg": "#F9E8E6",
    "amber": "#986218", "amber-bg": "#F8EEDC",
    "blue": "#526C85", "blue-bg": "#EAF0F5",
}

DARK = {
    "bg": "#211F1E", "card": "#2A2725", "surface": "#2A2725",
    "surface-sunken": "#24211F", "surface-hover": "#35302D",
    "card-border": "#47403B", "border": "#62564D", "line": "#3E3732",
    "text": "#EDE7E0", "text-strong": "#FAF4ED", "sub": "#BEB1A6",
    "faint": "#B0A196", "accent": "#E2A4B5", "accent-d": "#F1BBC9",
    "accent-bg": "#493139", "accent-lt": "#9B6C7A",
    "green": "#8BC9B0", "green-bg": "#263D32",
    "red": "#F29C9E", "red-bg": "#492D2D",
    "amber": "#E4BA79", "amber-bg": "#453823",
    "blue": "#A0BCD6", "blue-bg": "#2C3744",
}


def css_variables() -> str:
    def block(selector: str, colors: dict) -> str:
        return selector + "{" + ";".join(f"--{key}:{value}" for key, value in colors.items()) + "}"

    return block(":root", LIGHT) + block(':root[data-theme="dark"]', DARK)
