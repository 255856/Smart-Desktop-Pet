"""Web 与桌面窗口共用的界面配色。"""
from __future__ import annotations

LIGHT = {
    "bg": "#F6F3EE", "card": "#FFFEFB", "surface": "#FFFEFB",
    "surface-sunken": "#EFEAE3", "surface-hover": "#F4EFE9",
    "card-border": "#E4DDD5", "border": "#D8CEC4", "line": "#EBE5DE",
    "text": "#302E2D", "text-strong": "#302E2D", "sub": "#716A65",
    "faint": "#80756E", "accent": "#9D4C63", "accent-d": "#853D52",
    "accent-bg": "#F2E4E7", "accent-lt": "#C792A2",
    # role-accent：狼人杀角色标签色（区分角色用）。旧的深紫在浅底上只有
    # 3.34:1，压「自己座位」的玫瑰底更低；这里换一组够对比度的紫。
    # 两张表都必须有，且色值不能与别的令牌重叠（令牌解析先于十六进制反查）。
    "role-accent": "#553499",
    "green": "#367565", "green-bg": "#E7F1EB",
    "red": "#B34248", "red-bg": "#F9E8E6",
    # danger 与 red 同值，只给按钮/边框语义用（深色下单独给一档更亮的红）。
    # 注意这层依赖：深色反查 mapping 按 LIGHT 插入序构建（后写覆盖），
    # 同值令牌里 danger 排在 red 后面，所以写死 #B34248 的 QSS 实际映射到
    # DARK["danger"]。哪天给 danger 单独一档红，那些写死色值的 QSS 会跟着变色 ——
    # 新配色一律写 @danger，别写 hex。
    "danger": "#B34248",
    "amber": "#986218", "amber-bg": "#F8EEDC",
    # amber-d：琥珀色通道（狼人杀密语）的标题/正文色。
    # @amber 压 @amber-bg 只有 4.46:1，达不到 4.5 的正文对比度，用深一档的 amber-d。
    "amber-d": "#7A4A12",
    "blue": "#526C85", "blue-bg": "#EAF0F5",
    # 输入与对话框（原来散在各个窗口里，深色下不跟随）
    "input-bg": "#FFFFFF", "input-focus-bg": "#FEFEFF",
    "field-border": "#E3DCD4",
    "dialog-surface": "#FFFFFF", "dialog-text": "#4A4A5E", "dialog-sub": "#716A65",
    # 桌宠气泡
    "bubble-bg": "#FFFFFF", "bubble-text": "#302E2D", "bubble-border": "#E4DDD5",
    # 半透明浮层与状态条（overlay 与 veil 目前同色：两处语义不同，用的是同一个紫）
    "overlay": "#3A2E6E", "veil": "#3A2E6E", "veil-text": "#FFFFFF",
    "meter-track": "#FFFFFF",
}

DARK = {
    "bg": "#211F1E", "card": "#2A2725", "surface": "#2A2725",
    "surface-sunken": "#24211F", "surface-hover": "#35302D",
    "card-border": "#47403B", "border": "#62564D", "line": "#3E3732",
    "text": "#EDE7E0", "text-strong": "#FAF4ED", "sub": "#BEB1A6",
    "faint": "#B0A196", "accent": "#E2A4B5", "accent-d": "#F1BBC9",
    "accent-bg": "#493139", "accent-lt": "#9B6C7A",
    "role-accent": "#CBB6F5",
    "green": "#8BC9B0", "green-bg": "#263D32",
    "red": "#F29C9E", "red-bg": "#492D2D",
    "danger": "#F29C9E",
    "amber": "#E4BA79", "amber-bg": "#453823",
    "amber-d": "#F0C98F",
    "blue": "#A0BCD6", "blue-bg": "#2C3744",
    "input-bg": "#24211F", "input-focus-bg": "#35302D",
    "field-border": "#4A423C",
    "dialog-surface": "#2A2725", "dialog-text": "#EDE7E0", "dialog-sub": "#BEB1A6",
    "bubble-bg": "#2A2725", "bubble-text": "#EDE7E0", "bubble-border": "#47403B",
    # overlay 与 veil 与浅色表同色同义
    "overlay": "#1B1A19", "veil": "#1B1A19", "veil-text": "#EDE7E0",
    "meter-track": "#35302D",
}


def css_variables() -> str:
    def block(selector: str, colors: dict) -> str:
        return selector + "{" + ";".join(f"--{key}:{value}" for key, value in colors.items()) + "}"

    return block(":root", LIGHT) + block(':root[data-theme="dark"]', DARK)
