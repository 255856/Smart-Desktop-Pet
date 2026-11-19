"""按功能合并的回归用例。"""

import re
from pathlib import Path
import pytest
from tests.support.colors import _contrast_ratio
from app.core.qt.ui_theme import DARK, LIGHT
from app.ui.theme_manager import install_theme


ROOT = Path(__file__).resolve().parents[2]


def test_tool_catalog_progress_search_and_state_explanation(qapp):
    from app.core.qt.qt_compat import QComboBox, QLabel, QLineEdit, QListWidget, QProgressBar
    from app.ui.chat_window.tool_unlock_dialog import build_tool_unlock_dialog
    from app.modules.pet.state import PetState
    from app.modules.pet.feedback import StateSnapshot
    state = PetState(level=8, feeling=20, strength_food=20, likability=50)
    dlg = build_tool_unlock_dialog(
        level=8, unlocked_display={"read_file", "set_volume"},
        level_to_tools={1: [("read_file", "SAFE", "读取文件内容。")],
                        3: [("set_volume", "MEDIUM", "设置系统音量。")],
                        10: [("run_script", "IRREVERSIBLE", "运行脚本。") ]},
        rewards={}, celebrate={}, snapshot=StateSnapshot.from_state(state), exp_to_next=100,
    )
    try:
        dlg.show()
        qapp.processEvents()
        progress = dlg.findChild(QProgressBar, "unlock_progress")
        assert (progress.value(), progress.maximum()) == (2, 3)
        search = dlg.findChild(QLineEdit, "tool_search")
        catalog = dlg.findChild(QListWidget, "tool_catalog")
        details = dlg.findChild(QLabel, "tool_details")
        search.setText("音量")
        assert [catalog.item(i).isHidden() for i in range(3)] == [True, False, True]
        assert "当前决定：本轮暂停" in details.text()
        assert "基础权限：允许" in details.text()
        assert "心情与饱食均低" in details.text()
        search.clear()
        status = dlg.findChild(QComboBox, "tool_status_filter")
        status.setCurrentIndex(2)
        assert "待解锁（需要 Lv.10）" in details.text()
        search.setText("不存在")
        assert all(catalog.item(i).isHidden() for i in range(3))
        assert "没有符合条件" in details.text()
        assert dlg.width() <= dlg.screen().availableGeometry().width()
        assert dlg.height() <= dlg.screen().availableGeometry().height()
    finally:
        dlg.close()


def test_tool_catalog_matches_runtime_registration_and_server_levels(qapp, monkeypatch):
    from types import SimpleNamespace
    from app.agents.tools import Tool, ToolRegistry, _unlock
    from app.ui.chat_window import ChatWindow
    import app.ui.chat_window.tool_unlock_dialog as ui
    from app.core.configuration.companion_config import _build_from_dict
    cfg = _build_from_dict({"tool_unlock": {"mcp_levels": {"aw": 3}}})
    assert cfg.tool_unlock.mcp_levels == {"aw": 3}
    monkeypatch.setattr(_unlock, "_LOADED", True)
    monkeypatch.setattr(_unlock, "TOOL_UNLOCK", {1: ["read_file", "not_registered"]})
    monkeypatch.setattr(_unlock, "MCP_SERVER_LEVELS", {"aw": 3})
    reg = ToolRegistry()
    for name in ("read_file", "new_unconfigured", "mcp_aw_query", "mcp_browser_click"):
        reg.register(Tool(name, "测试工具", {}, lambda: "ok"))
    reg.get("mcp_browser_click").gateway_only = True
    # 显示清单必须遵循白名单，不能把不可调用的工具计入进度。
    monkeypatch.setattr(reg, "_allowlist_allows", lambda name, **_: (name != "new_unconfigured", ""))
    assert "new_unconfigured" in reg.names(1)
    assert "mcp_aw_query" in reg.names(3)
    assert "mcp_aw_query" not in reg.names(2)
    assert "mcp_aw_query" in _unlock.compute_unlocked(3, mcp_names=["mcp_aw_query"])
    captured = {}
    monkeypatch.setattr(ui, "build_tool_unlock_dialog", lambda **kw: (captured.update(kw) or SimpleNamespace(exec_=lambda: None)))
    fake = SimpleNamespace(level_provider=lambda: 3, _state_provider=None, registry=reg, langchain_cfg=None)
    ChatWindow._open_tool_unlock(fake)
    assert captured["unlocked_display"] == {"read_file", "mcp_aw_query"}
    assert set(captured["level_to_tools"]) == {1, 3}
    assert {entry[0] for entries in captured["level_to_tools"].values() for entry in entries} == {"read_file", "mcp_aw_query"}


EXISTING_RGBA = (
    "background-color: rgba(255,255,255,242);",
    # rgba(58,46,110,160) 不在这儿了：删掉同值的 veil 之后它在浅色表里
    # 唯一命中 overlay，深色下会被换成 rgba(27,26,25,160)（半透明保留、跟随主题）。
    "border: 1px solid rgba(255,255,255,45);",
    "background: rgba(255,255,255,26);",
    "color: rgba(255,255,255,190);",
    "background-color: rgba(255,255,255,200);",
)


def test_theme_translate_keeps_unknown_token_placeholder(qapp):
    """令牌名不存在时占位符原样保留，不能替换掉。"""
    from app.ui.theme_manager import install_theme

    manager = install_theme("dark")
    try:
        assert manager.translate("color: @not-a-real-token;") == "color: @not-a-real-token;"
    finally:
        install_theme("light")


def test_theme_translate_only_replaces_rgba_on_unique_token_hit(qapp):
    """rgba 只在色值唯一命中一个令牌时才换色，换完 alpha 保留。"""
    from app.core.qt.ui_theme import DARK
    from app.ui.theme_manager import install_theme

    manager = install_theme("dark")
    try:
        # #ffffff 对应 5 个令牌（气泡底/对话框底/遮罩文字/…），说不清是哪个语义，不换
        assert manager.translate("background: rgba(255,255,255,242);") == \
               "background: rgba(255,255,255,242);"
        # #fefeff 只对应 input-focus-bg，换成它的深色值，alpha 原样保留
        dark = DARK["input-focus-bg"]
        assert manager.translate("background: rgba(254,254,255,128);") == \
               "background: rgba(%d,%d,%d,128);" % (
                   int(dark[1:3], 16), int(dark[3:5], 16), int(dark[5:7], 16))
    finally:
        install_theme("light")


def test_theme_translate_keeps_existing_rgba_styles_untouched(qapp):
    """既有的 rgba 样式在深色下逐字不变（桌宠气泡/状态栏不能被改色）。"""
    from app.ui.theme_manager import install_theme

    manager = install_theme("dark")
    try:
        for style in EXISTING_RGBA:
            assert manager.translate(style) == style, style
    finally:
        install_theme("light")


def test_theme_translate_keeps_legacy_hex_mapping(qapp):
    """旧的十六进制反查保持原样：#ffffff → DARK card 等。"""
    from app.core.qt.ui_theme import DARK
    from app.ui.theme_manager import install_theme

    manager = install_theme("dark")
    try:
        assert manager.translate("background: #ffffff;") == "background: %s;" % DARK["card"]
        assert manager.translate("background: #fff;") == "background: %s;" % DARK["bg"]
        assert manager.translate("color: #2c2c38;") == "color: %s;" % DARK["text"]
    finally:
        install_theme("light")


def test_window_chrome_no_longer_hardcodes_chrome_colors():
    """这些 chrome 色值在深色主题下不跟随，导致浅底浅字。

    注意：记忆分类色（#a5f3fc 等）、狼人杀角色色（#7c6cf0）与渐变按钮的紫色
    是有意的语义色板 / 留给配色收口任务，不在本次收口范围内，所以不在表里。
    """
    banned = (
        # 第一轮：输入框、对话框、按钮的浅色 chrome
        "#fefeff", "#fbfbff", "#4a4a5e", "#9a97a8", "#f5f5fa", "#e8e8f0",
        # 边框与底色
        "#e3e1f0", "#e0e0ee", "#e7e3f5", "#e6e4f5", "#ececf3",
        "#f7f6fc", "#f7f7fb", "#fcfbff", "#f1ecff", "#d8ccfa",
        # 悬停 / 选中 / 危险按钮
        "#c4b5fd", "#fee2e2", "#c2c2d0", "#b3b3c2", "#c4b8f5",
        "#f3c6cf", "#fdeef1", "#a8a8b8",
        # 气泡文字（深色下深字压深底的真凶）
        "#55507a", "#c0392b", "#b8860b", "#8a7431", "#b03a3a", "#d6455d",
        # 座位文字（死座浅底浅字）
        "#f2f2f5", "#e4e4ea", "#fff1f2", "#f3b6bd", "#f1b4b4",
        "#9a97b8", "#a9a9b5",
        # 其它内联文字色
        "#8a8a99", "#8a8f99", "#d97706", "#16a34a", "#d5d2e6",
        "#a0a0b4", "#a9a9bc", "#2c2c38",
    )
    for rel in ("app/ui/memory_panel.py", "app/ui/games/werewolf_window.py"):
        src = (ROOT / rel).read_text("utf-8").lower()
        for color in banned:
            assert color not in src, f"{rel} 还留着 chrome 色 {color}"


def test_memory_panel_qss_follows_theme_tokens(qapp):
    """记忆面板输入框聚焦底色要跟着主题走：深色下不再是近白底。

    浅色与深色的 input-focus-bg 色值不同，按名字解析才不会取错令牌。
    """
    from app.core.qt.ui_theme import DARK, LIGHT
    from app.ui.memory_panel import _MEMORY_QSS
    from app.ui.theme_manager import install_theme

    manager = install_theme("dark")
    try:
        dark_qss = manager.translate(_MEMORY_QSS).lower()
    finally:
        install_theme("light")

    assert DARK["input-focus-bg"].lower() in dark_qss, "深色下聚焦底色没换成深色令牌"
    assert LIGHT["input-focus-bg"].lower() not in dark_qss, "深色下还留着浅色的聚焦底色"
    assert DARK["input-bg"].lower() in dark_qss
    assert DARK["field-border"].lower() in dark_qss


OLD_PALETTE = (
    # 简报 Step 1 的 13 个
    "#a78bfa", "#7c6cf0", "#9a7ef8", "#6a58e0", "#6d28d9", "#ede9fe",
    "#c4b5fd", "#4a3d6e", "#e0dfe8", "#faf8ff",
    "#e5e7eb", "#1f2937", "#b91c1c",
    # 修复轮 1：头像窗灰紫、tooltip 调色板、头像渐变、语音条、滚动按钮、风险色板
    "#9a9aac", "#7a7a8c", "#e89aae", "#f9a8d4", "#ec6aa9",
    "#60a5fa", "#3b6cf0", "#e0e7ff", "#4338ca", "#4f46e5",
    "#b7b7c4", "#eee7f5", "#fdf4fb", "#5a4a36", "#ebe3d6",
    "#475569", "#2f8f1e", "#1f6fc4", "#b8860b", "#c2521a", "#c02626",
    "#5aa845", "#8a5a08", "#8f8f9e", "#3a9e5c", "#e8a33d",
    # Live2D 场景窗的旧浅色 chrome
    "#e3e1f0", "#eceaf5", "#fbfbfe", "#e0e0ee", "#d5d2e6", "#c9c5e0",
    # 各窗口按钮的旧浅色态
    "#f3c6cf", "#fdeef1", "#c9b8bd", "#efe4e7", "#faf6f7",
    "#b3b3c2", "#f5f5fa", "#e8e8f0", "#fff5f8", "#2c2c38",
)


MEMORY_CATEGORY_KEEP = (
    "#be185d", "#fce7f3", "#fbcfe8", "#1d4ed8", "#dbeafe", "#bfdbfe",
    "#b45309", "#fef3c7", "#fde68a", "#047857", "#d1fae5", "#a7f3d0",
    "#6d28d9", "#ede9fe", "#ddd6fe", "#0e7490", "#cffafe", "#a5f3fc",
    "#475569", "#f1f5f9", "#e2e8f0",
)


COLLECTED_FILES = {
    "app/ui/games/gomoku_window.py": (),
    "app/ui/games/xiangqi_window.py": (),
    "app/ui/games/werewolf_window.py": (),
    "app/ui/chat_window/tool_unlock_dialog.py": (),
    "app/ui/chat_window/confirm_dialog.py": (),
    "app/ui/chat_window/command_completer.py": (),
    "app/ui/chat_window/avatar_picker.py": (),
    "app/ui/chat_window/chrome.py": (),
    "app/ui/chat_window/voice.py": (),
    "app/ui/chat_window/utils.py": (),
    "app/ui/chat_window/scrolling.py": (),
    "app/ui/chat_window/__init__.py": (),
    "app/ui/memory_panel.py": MEMORY_CATEGORY_KEEP,
    "app/ui/live2d_scene_dialog.py": (),
}


def test_no_purple_or_tailwind_palette_left_in_ui():
    """本轮收口的文件里不能再有旧紫 / Tailwind 灰蓝 / 各窗口本地副本色。

    文件清单覆盖本轮所有收口文件（修复轮 1 补齐）：清单只列一部分时，
    测试名会比它实际检查的范围宽，看着绿其实没测到。
    """
    for rel, keep in COLLECTED_FILES.items():
        src = (ROOT / rel).read_text("utf-8").lower()
        for color in OLD_PALETTE:
            if color in keep:
                continue
            assert color not in src, f"{rel} 还留着 {color}"


def test_current_token_resolves_and_rejects_unknown():
    """公共 helper：按当前主题取令牌色值；令牌名写错要报错，不能静默回退成黑色。"""
    from app.core.qt.ui_theme import DARK, LIGHT, current_token

    assert current_token("accent", dark=False) == LIGHT["accent"]
    assert current_token("accent", dark=True) == DARK["accent"]
    with pytest.raises(KeyError):
        current_token("no-such-token", dark=False)


def test_risk_tokens_meet_contrast_on_chip_background():
    """六档风险色压 chip 底色（@surface），两个主题都要 ≥ 4.5:1。

    旧的写死色在深色下只有 2.5~3.6:1，最差的「危险」档几乎看不见。
    """
    from app.core.qt.ui_theme import DARK, LIGHT

    for key in ("risk-safe", "risk-low", "risk-medium", "risk-high",
                "risk-irreversible", "risk-unknown"):
        for table in (LIGHT, DARK):
            ratio = _contrast_ratio(table[key], table["surface"])
            assert ratio >= 4.5, (
                f"{key} {table[key]} 压 chip 底色 {table['surface']} 只有 {ratio:.2f}:1")


def test_danger_d_token_meets_contrast_with_bg_text():
    """危险按钮 hover 档（danger-d）：底色配 @bg 文字，两个主题都要够。"""
    from app.core.qt.ui_theme import DARK, LIGHT

    for table in (LIGHT, DARK):
        ratio = _contrast_ratio(table["bg"], table["danger-d"])
        assert ratio >= 4.5, (
            f"{table['danger-d']} 压文字 {table['bg']} 只有 {ratio:.2f}:1")


def test_confirm_dialog_hover_changes_background_not_border():
    """「允许执行」的悬停反馈要改底色，不能加边框（加边框会让内容位移 1px）。"""
    src = (ROOT / "app/ui/chat_window/confirm_dialog.py").read_text("utf-8")
    assert "background:@danger-d" in src, "危险按钮的悬停没换成底色变化"
    start = src.index("self._yes_btn.setStyleSheet(")
    end = src.index("self._yes_btn.clicked", start)
    button_qss = src[start:end]
    assert "border:1px solid" not in button_qss, "危险按钮又加了描边（会让内容位移）"


def test_role_accent_token_exists_in_both_themes():
    """角色标签通过同名令牌取色，两个主题都必须提供。"""
    from app.core.qt.ui_theme import DARK, LIGHT

    assert "role-accent" in LIGHT, "浅色表缺 role-accent"
    assert "role-accent" in DARK, "深色表缺 role-accent"


def test_danger_confirm_dialog_uses_plain_chinese_labels(qapp):
    """危险确认弹窗：去掉 ⚠/✗/✓ 符号，按钮文案说清默认是拒绝。"""
    from app.core.qt.qt_compat import QLabel
    from app.ui.chat_window.confirm_dialog import _DangerConfirmDialog

    dlg = _DangerConfirmDialog("run_shell", "cmd: echo hi")
    try:
        labels = [lb.text() for lb in dlg.findChildren(QLabel)]
        assert any(t.startswith("桌宠想要调用危险工具：") for t in labels), labels
        assert not any("⚠" in t for t in labels), labels
        assert dlg._no_btn.text() == "拒绝（默认）", dlg._no_btn.text()
        assert dlg._yes_btn.text() == "允许执行", dlg._yes_btn.text()
    finally:
        dlg.close()


def test_unlock_dialog_states_use_theme_tokens(qapp):
    """解锁窗三态（当前等级 / 已完成 / 未解锁）改走令牌，不再用硬编码副本。"""
    from app.ui.chat_window.tool_unlock_dialog import LevelTimeline
    from app.ui.ui_style import UNLOCK_QSS

    for token in ("@accent", "@green", "@faint"):
        assert token in UNLOCK_QSS, f"解锁窗皮肤里没有 {token}"
    for value in ("#F59E0B", "#ECFDF5", "#A0A0B0", "#FFF7E6", "#F4F4F8"):
        assert value.lower() not in UNLOCK_QSS.lower(), f"解锁窗皮肤还留着 {value}"

    states = LevelTimeline._STATE_STYLE
    for name, colors in states.items():
        for color in colors:
            assert not color.startswith("#"), f"{name} 状态还在写死色值 {color}"
    assert "accent" in states["current"]
    assert "green" in states["done"]
    assert "faint" in states["locked"]

    src = (ROOT / "app/ui/chat_window/tool_unlock_dialog.py").read_text("utf-8")
    assert "qlineargradient" not in src, "进度条还在用紫色渐变"


def test_focus_styles_exist_for_buttons():
    """按钮与图标按钮都要有焦点样式（QSS 没有 outline，只能用边框表示）。"""
    from app.ui import ui_style

    assert "QPushButton:focus" in ui_style.CHAT_QSS, "按钮没有焦点样式"
    assert "QToolButton:focus" in ui_style.CHAT_QSS, "图标按钮没有焦点样式"


def test_focus_ring_uses_theme_tokens():
    """焦点描边写令牌名，不能写死色值（否则深色主题下不跟随）。"""
    from app.ui import ui_style

    for qss in (ui_style.CHAT_QSS, ui_style.DIALOG_QSS):
        focus_rules = [line for line in qss.splitlines() if ":focus" in line]
        assert focus_rules, "样式表里没有焦点规则"
        for line in focus_rules:
            assert "@accent" in line or "@bg" in line or "@input-focus-bg" in line, \
                f"焦点规则要写令牌名：{line.strip()}"
            assert not re.search(r"#[0-9a-fA-F]{3,6}\b", line), \
                f"焦点规则里写死了色值：{line.strip()}"


def test_focus_ring_does_not_change_button_metrics():
    """聚焦不能改变按钮尺寸 —— 边框宽度一变，文字就会跳位。

    QSS 的按钮常态边框是 1.5px，聚焦时如果换成 2px，按钮会长 1px、文字跟着挪。
    所以聚焦规则只许改颜色；常态是 none 的按钮（发送 / 主按钮）要提前给一条
    等宽的透明边框，聚焦时只换颜色。
    """
    from app.ui import ui_style

    for qss in (ui_style.CHAT_QSS, ui_style.DIALOG_QSS):
        for line in qss.splitlines():
            if ":focus" not in line:
                continue
            assert not re.search(r"border(-[a-z]+)?\s*:\s*\d", line), \
                f"聚焦态改了边框宽度，按钮文字会跳位：{line.strip()}"
    # 无边框按钮要给等宽透明边框，否则聚焦时长出 3px
    assert "QPushButton#send_btn" in ui_style.CHAT_QSS
    send_rule = re.search(r"QPushButton#send_btn\s*\{[^}]*\}", ui_style.CHAT_QSS)
    assert send_rule, "找不到发送按钮样式"
    assert "1.5px solid transparent" in send_rule.group(0), \
        "发送按钮常态要给等宽透明边框，聚焦时才不会让按钮变长"


TASK14_FILES = (
    "app/ui/pet_panel.py",
    "app/ui/chat_window/history_dialog.py",
    "app/ui/widgets/file_dialog.py",
    "app/ui/chat_window/__init__.py",
)


TASK14_BANNED_HEX = (
    "#fbfafd", "#eceaf5", "#3d3d50", "#8a8a9c", "#a8a8b8", "#8e8e93", "#ffcccc",
)


def test_task14_no_local_chrome_hex():
    """这批写死色值要清掉，换成令牌名。"""
    for rel in TASK14_FILES:
        src = (ROOT / rel).read_text("utf-8").lower()
        for color in TASK14_BANNED_HEX:
            assert color not in src, f"{rel} 里还留着写死色 {color}"


def test_task14_rich_text_uses_runtime_token():
    """富文本 HTML 不认 @令牌：那种地方必须运行时取实色。"""
    for rel in ("app/ui/chat_window/history_dialog.py",
                "app/ui/widgets/file_dialog.py"):
        src = (ROOT / rel).read_text("utf-8")
        assert "current_token" in src, f"{rel} 的富文本没有走 current_token"


def test_task14_file_dialog_qss_uses_tokens():
    """文件操作窗的 QSS 部分走令牌名。"""
    src = (ROOT / "app/ui/widgets/file_dialog.py").read_text("utf-8")
    for token in ("@card", "@card-border", "@sub", "@faint"):
        assert token in src, f"文件操作窗皮肤里没有 {token}"


def _ui_style_source() -> str:
    """ui_style.py 源码（剥掉 data-URI 图片，那不是颜色）。"""
    src = (ROOT / "app/ui/ui_style.py").read_text("utf-8")
    return re.sub(r'url\("[^"]*"\)', "url()", src)


def test_ui_style_has_no_hex_color_values():
    """ui_style.py 里不该再有 hex 色值：颜色只认令牌表。"""
    hits = re.findall(r"#[0-9a-fA-F]{6}\b", _ui_style_source())
    assert not hits, f"ui_style.py 里还留着 hex 色值：{sorted(set(hits))}"


def test_all_token_names_resolve_to_their_theme_values(qapp):
    """按令牌名取色的结果必须准确，无需强迫两张表的 RGB 集合不相交。"""
    from app.core.qt.ui_theme import DARK, LIGHT
    from app.ui.theme_manager import install_theme

    assert set(LIGHT) == set(DARK), LIGHT.keys() ^ DARK.keys()
    try:
        for mode, table in (("light", LIGHT), ("dark", DARK)):
            manager = install_theme(mode)
            for key, value in table.items():
                assert manager.translate(f"color: @{key};") == f"color: {value};"
    finally:
        install_theme("light")


def test_ui_style_qss_blocks_use_token_names():
    """剩下的 QSS 块只能写令牌名，不能写死色值。"""
    from app.ui import ui_style

    for name in ("WINDOW_CARD_QSS", "TITLEBAR_QSS", "_SPINBOX_ARROWS_QSS",
                 "MESSAGE_BOX_QSS", "COMMON_QSS", "DIALOG_QSS", "CHAT_QSS",
                 "UNLOCK_QSS", "MENU_QSS"):
        qss = getattr(ui_style, name)
        assert not re.search(r"#[0-9a-fA-F]{3,8}\b", qss), f"{name} 里还写死了色值"
        assert "@" in qss, f"{name} 里没有令牌名"


def test_semantic_palette_colors_are_not_hijacked_by_dark_mode(qapp):
    """聊天调色板进了令牌表，但不能把记忆分类色这类语义色板一起带走。

    记忆分类色是刻意保留的（深色下仍是浅底标签），
    不该因为跟某个 chat-* 令牌同值就被悄悄换成深色。
    """
    from app.ui.theme_manager import install_theme

    manager = install_theme("dark")
    try:
        for color in ("#fef3c7", "#b45309", "#a5f3fc", "#475569"):
            assert manager.translate("background:%s;" % color) == \
                "background:%s;" % color, f"语义色板 {color} 被深色主题改掉了"
    finally:
        install_theme("light")


def test_public_qss_blocks_resolve_to_valid_qss(qapp):
    """公共皮肤块里的 @令牌 必须能被主题管理器解析成实色。

    没解析的 @令牌 不是合法 QSS：Qt 的样式表解析器遇到它会报错，
    整张样式表作废（标题栏的 font-size 规则就跟着丢了）。
    """
    from app.ui import ui_style
    from app.ui.theme_manager import install_theme

    manager = install_theme("light")
    try:
        for name in ("WINDOW_CARD_QSS", "TITLEBAR_QSS", "_SPINBOX_ARROWS_QSS",
                     "MESSAGE_BOX_QSS", "COMMON_QSS", "DIALOG_QSS", "CHAT_QSS",
                     "UNLOCK_QSS", "MENU_QSS"):
            resolved = manager.translate(getattr(ui_style, name))
            assert "@" not in resolved, f"{name} 里有没解析的 @令牌"
    finally:
        install_theme("light")


def test_mood_colors_follow_theme(qapp):
    """桌宠心情色走令牌：深色下要够亮才看得出心情。"""
    from app.core.qt.ui_theme import DARK, LIGHT
    from app.ui.chat_window.rendering import _mood_color
    from app.ui.theme_manager import install_theme

    assert _mood_color("mood-high") == LIGHT["mood-high"]
    try:
        install_theme("dark")
        assert _mood_color("mood-high") == DARK["mood-high"]
        ratio = _contrast_ratio(DARK["mood-high"], DARK["card"])
        assert ratio >= 4.5, f"深色下心情色只有 {ratio:.2f}:1"
    finally:
        install_theme("light")


def test_token_color_can_equal_another_light_color(qapp, monkeypatch):
    manager = install_theme("dark")
    try:
        monkeypatch.setitem(DARK, "bubble-bg", LIGHT["text"])
        assert manager.translate("background: @bubble-bg;") == f"background: {LIGHT['text']};"
    finally:
        install_theme("light")


def test_semantic_rgba_stays_unchanged_like_semantic_hex(qapp):
    manager = install_theme("dark")
    try:
        # 这是聊天文件大小的语义色；遗留 QSS 反查不应把它认成界面底色。
        style = "color: #92400e; background: rgba(146,64,14,128);"
        assert manager.translate(style) == style
    finally:
        install_theme("light")
