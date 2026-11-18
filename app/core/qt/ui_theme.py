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
    # danger-d：危险按钮的悬停/按下档（更深一档红）。浅色用 #96363C
    # （ui_style 里原先写死的就是这个值），深色用更亮的一档 —— 两个主题下
    # 按钮文字（@bg）都够对比度。
    "danger-d": "#96363C",
    "amber": "#986218", "amber-bg": "#F8EEDC",
    # amber-d：琥珀色通道（狼人杀密语）的标题/正文色。
    # @amber 压 @amber-bg 只有 4.46:1，达不到 4.5 的正文对比度，用深一档的 amber-d。
    "amber-d": "#7A4A12",
    "blue": "#526C85", "blue-bg": "#EAF0F5",
    # 工具风险档（只读 / 轻改 / 中等 / 高危 / 危险 / 扩展）：六档要互相区分，
    # 令牌表里单独给一组；两个主题下压 chip 底色（@surface）都 ≥ 4.5:1。
    "risk-safe": "#2F6B3E",
    "risk-low": "#1F5FA8",
    "risk-medium": "#8A5A08",
    "risk-high": "#B24A17",
    "risk-irreversible": "#9E2B2B",
    "risk-unknown": "#6B6670",
    # 输入与对话框（原来散在各个窗口里，深色下不跟随）
    "input-bg": "#FFFFFF", "input-focus-bg": "#FEFEFF",
    "field-border": "#E3DCD4",
    "dialog-surface": "#FFFFFF", "dialog-text": "#4A4A5E", "dialog-sub": "#716A65",
    # 桌宠气泡
    "bubble-bg": "#FFFFFF", "bubble-text": "#302E2D", "bubble-border": "#E4DDD5",
    # 半透明浮层与状态条：面板本体走 overlay，面板上的文字走 veil-text。
    # （原来还有一个同值的 veil：色值重复会让 rgba 反查命中两个令牌、
    #   按规则不换色，状态栏在深色下就不跟随主题了，所以删掉。）
    "overlay": "#3A2E6E", "veil-text": "#FFFFFF",
    # 桌宠状态条的四条进度色：压在轨道（白 10% 压面板 ≈ #4E437D）上都要 ≥ 3:1，
    # 实测 4.23 / 4.99 / 3.84 / 4.24。
    "meter-strength": "#64C896", "meter-food": "#D8C566",
    "meter-drink": "#6AB4E8", "meter-feeling": "#EDA57E",
    # （原来的 meter-track 删了：状态栏的轨道是「白 10% 压在面板上」的玻璃槽，
    #   两个主题同色才像玻璃；做成不透明令牌在深色下会变成一块死板的灰砖，
    #   而且它压面板只有 1.33:1，几乎看不见。）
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
    "danger-d": "#F7B9BA",
    "amber": "#E4BA79", "amber-bg": "#453823",
    "amber-d": "#F0C98F",
    "blue": "#A0BCD6", "blue-bg": "#2C3744",
    "risk-safe": "#7FC79A",
    "risk-low": "#8FB8E8",
    "risk-medium": "#E5C07B",
    "risk-high": "#EDA06A",
    "risk-irreversible": "#F09090",
    "risk-unknown": "#B5AEB8",
    "input-bg": "#24211F", "input-focus-bg": "#35302D",
    "field-border": "#4A423C",
    "dialog-surface": "#2A2725", "dialog-text": "#EDE7E0", "dialog-sub": "#BEB1A6",
    "bubble-bg": "#2A2725", "bubble-text": "#EDE7E0", "bubble-border": "#47403B",
    # overlay 与浅色表同义：半透明浮层 / 状态条面板的本色
    "overlay": "#1B1A19", "veil-text": "#EDE7E0",
    # 状态条四色（深色档）：压在轨道（白 10% 压面板 ≈ #323130）上
    # 实测 7.43 / 8.41 / 6.59 / 6.76
    "meter-strength": "#7AD6A8", "meter-food": "#E4D07A",
    "meter-drink": "#7CC0F0", "meter-feeling": "#F0AC84",
}


def current_token(name: str, app=None, *, dark: bool | None = None) -> str:
    """按当前主题取令牌色值。

    dark 省略时按 app 的 "petTheme" 属性判断（没装主题时按浅色）。
    令牌名不存在抛 KeyError —— 静默回退成黑色会把配色错误藏起来。
    """
    if dark is None:
        dark = bool(app is not None and app.property("petTheme") == "dark")
    table = DARK if dark else LIGHT
    if name not in table:
        raise KeyError(f"未知界面令牌：{name}")
    return table[name]


def css_variables() -> str:
    def block(selector: str, colors: dict) -> str:
        return selector + "{" + ";".join(f"--{key}:{value}" for key, value in colors.items()) + "}"

    return block(":root", LIGHT) + block(':root[data-theme="dark"]', DARK)
