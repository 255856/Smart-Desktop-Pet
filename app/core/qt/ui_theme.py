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
    # 按下态的强调底色（比 accent-bg 再深一档，给按钮一点按压反馈）
    "accent-bg-d": "#E9D6DB",
    # 半透明浮层（提示气泡）的描边：浮层本体走 overlay，描边要跟着它
    "overlay-border": "#4A4370",
    # 危险按钮的按下档（比 danger-d 再深一档）
    "danger-d2": "#853036",
    # 桌宠心情色（语义色板）：樱粉 / 蜜桃 / 雾蓝 / 无数据暖灰。
    # 用来把桌宠的心情直接画成聊天气泡左边那道色带。
    "mood-high": "#9D4C63",
    "mood-mid": "#FFB88A",
    "mood-low": "#B8C5D6",
    "mood-none": "#D8D2C8",
    # 聊天正文调色板（chat-* 前缀）：原来是一份独立的两张 dict，
    # 搬进令牌表之后颜色只有一个真源。色值原样搬过来 —— 聊天消息外观零变化。
    #   bg-*     各种底色（页面 / 用户 / 引用 / 代码 / 终端 / 文件改动 / 计划卡）
    #   border-* 各种描边（分隔线 / 引用 / 终端 / 摘要 / 文件改动 / 语音条）
    #   text-*   各种文字（正文 / 标题 / 弱化 / 工具行 / 终端 / 摘要 / 三点动画）
    #   accent   桌宠消息左侧色带；fg-terminal / voice-* 是终端与语音条专用
    "chat-bg-page": "#FFFEFB", "chat-bg-user": "#F2E4E7",
    "chat-bg-panel": "#EFEAE3", "chat-bg-soft": "#F6F3EE",
    "chat-bg-quote": "#F4EFE9", "chat-bg-code-inline": "#F2E4E7",
    "chat-bg-row-alt": "#F6F3EE", "chat-bg-file-edit": "#fef3c7",
    "chat-bg-plan": "#F4EFE9", "chat-bg-voice": "#f5f3ef",
    "chat-voice-btn-bg": "#ffffff", "chat-voice-bar": "#b9b3c9",
    "chat-bg-terminal": "#0f172a",
    "chat-border-line": "#EBE5DE", "chat-border-soft": "#E4DDD5",
    "chat-border-panel": "#D8CEC4", "chat-border-terminal": "#1e293b",
    "chat-border-quote": "#C792A2", "chat-border-summary": "#cbd5e1",
    "chat-border-file-edit-block": "#f59e0b", "chat-border-file-edit-row": "#fbbf24",
    "chat-border-plan": "#D8CEC4", "chat-border-voice": "#e4ded3",
    "chat-accent": "#9D4C63",
    "chat-text-body": "#302E2D", "chat-text-msg": "#302E2D",
    "chat-text-strong": "#302E2D", "chat-text-italic": "#374151",
    "chat-text-sub": "#716A65", "chat-text-muted": "#80756E",
    "chat-text-label": "#9D4C63", "chat-text-accent": "#9D4C63",
    "chat-text-h2": "#302E2D", "chat-text-h3": "#302E2D",
    "chat-text-quiet": "#475569", "chat-text-tool-name": "#0f172a",
    "chat-text-th": "#1f2937", "chat-text-think-head": "#64748b",
    "chat-text-think-pre": "#374151", "chat-text-terminal-head": "#94a3b8",
    "chat-text-terminal-cmd": "#a5f3fc", "chat-text-terminal-out": "#cbd5e1",
    "chat-text-exec-head": "#0891b2", "chat-text-exec-ok": "#16a34a",
    "chat-text-exec-fail": "#dc2626", "chat-fg-terminal": "#e2e8f0",
    "chat-text-file-edit": "#78350f", "chat-text-file-edit-head": "#b45309",
    "chat-text-file-edit-size": "#92400e", "chat-text-system": "#64748b",
    "chat-text-summary-who": "#7c8aa0", "chat-text-summary-ts": "#94a3b8",
    "chat-text-summary-body": "#64748b", "chat-text-dot": "#cbd5e1",
    "chat-text-dot-mid": "#dfa6b6", "chat-text-dot-active": "#9D4C63",
    "chat-text-preview": "#9ca3af", "chat-text-mark-ok": "#16a34a",
    "chat-text-mark-fail": "#dc2626", "chat-text-mark-cancel": "#9ca3af",
    "chat-text-mark-rejected": "#a45b2e", "chat-text-row-ok": "#15803d",
    "chat-text-row-fail": "#b91c1c", "chat-text-plan-head": "#9D4C63",
    "chat-text-plan-body": "#302E2D",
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
    # 按下态的强调底色 / 浮层描边 / 危险按钮按下档（深色档）
    "accent-bg-d": "#3B2831",
    "overlay-border": "#5A514B",
    "danger-d2": "#D98A8C",
    # 桌宠心情色（语义色板，深色档要够亮才看得出心情）
    "mood-high": "#E89FB2",
    "mood-mid": "#FFC79E",
    "mood-low": "#C3D0E0",
    "mood-none": "#C8C2BA",
    # 聊天正文调色板（chat-* 前缀）：值与浅色档一一对应，
    # 有 8 个值跟浅色档撞了（见报告：两表色值集合不许重叠），
    # 这里各加 1~2 个色阶，肉眼无差。
    "chat-bg-page": "#2A2725", "chat-bg-user": "#493139",
    "chat-bg-panel": "#24211F", "chat-bg-soft": "#211F1E",
    "chat-bg-quote": "#35302D", "chat-bg-code-inline": "#493139",
    "chat-bg-row-alt": "#262130", "chat-bg-file-edit": "#3a2f18",
    "chat-bg-plan": "#262036", "chat-bg-voice": "#2a2533",
    "chat-voice-btn-bg": "#332c42", "chat-voice-bar": "#5a5a78",
    "chat-bg-terminal": "#0b1220",
    "chat-border-line": "#3E3732", "chat-border-soft": "#47403B",
    "chat-border-panel": "#62564D", "chat-border-terminal": "#1f2a3d",
    "chat-border-quote": "#4b4683", "chat-border-summary": "#4B4B5F",
    "chat-border-file-edit-block": "#B4540A", "chat-border-file-edit-row": "#B4540A",
    "chat-border-plan": "#4a3f66", "chat-border-voice": "#3d3750",
    "chat-accent": "#E2A4B5",
    "chat-text-body": "#EDE7E0", "chat-text-msg": "#EDE7E0",
    "chat-text-strong": "#FAF4ED", "chat-text-italic": "#d7d1e6",
    "chat-text-sub": "#BEB1A6", "chat-text-muted": "#B0A196",
    "chat-text-label": "#E2A4B5", "chat-text-accent": "#E2A4B5",
    "chat-text-h2": "#EDE7E0", "chat-text-h3": "#EDE7E0",
    "chat-text-quiet": "#c3bcd6", "chat-text-tool-name": "#f1eef8",
    "chat-text-th": "#ece8f6", "chat-text-think-head": "#a49bba",
    "chat-text-think-pre": "#d7d1e6", "chat-text-terminal-head": "#95A4B9",
    "chat-text-terminal-cmd": "#7dd3fc", "chat-text-terminal-out": "#CCD6E2",
    "chat-text-exec-head": "#7dd3fc", "chat-text-exec-ok": "#4ade80",
    "chat-text-exec-fail": "#f87171", "chat-fg-terminal": "#E3E9F1",
    "chat-text-file-edit": "#fcd34d", "chat-text-file-edit-head": "#FCBF25",
    "chat-text-file-edit-size": "#d9a441", "chat-text-system": "#a9a1bb",
    "chat-text-summary-who": "#9fb0c4", "chat-text-summary-ts": "#8d97a8",
    "chat-text-summary-body": "#a6aec0", "chat-text-dot": "#4a4358",
    "chat-text-dot-mid": "#8a7c92", "chat-text-dot-active": "#f0a8bd",
    "chat-text-preview": "#9a92ab", "chat-text-mark-ok": "#4ade80",
    "chat-text-mark-fail": "#f87171", "chat-text-mark-cancel": "#9DA4B0",
    "chat-text-mark-rejected": "#e0a06a", "chat-text-row-ok": "#4ade80",
    "chat-text-row-fail": "#f87171", "chat-text-plan-head": "#E2A4B5",
    "chat-text-plan-body": "#e2ddf0",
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
