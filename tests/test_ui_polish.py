"""界面美化与体验收口的回归（令牌表、深色映射、各窗口收口）。"""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

# 本轮补齐的新令牌（veil 与 meter-track 后来删了，理由见 ui_theme.py 的注释）
NEW_TOKENS = (
    "input-bg", "input-focus-bg", "field-border",
    "dialog-surface", "dialog-text", "dialog-sub",
    "bubble-bg", "bubble-text", "bubble-border",
    "overlay", "veil-text",
    "meter-strength", "meter-food", "meter-drink", "meter-feeling",
)

# 桌宠气泡与状态栏里既有的 rgba（app/ui/pet_window.py）：
# 这些色值在 LIGHT 里不是唯一令牌，深色下必须逐字不变，
# 否则气泡会变成深底深字。
EXISTING_RGBA = (
    "background-color: rgba(255,255,255,242);",
    # rgba(58,46,110,160) 不在这儿了：删掉同值的 veil 之后它在浅色表里
    # 唯一命中 overlay，深色下会被换成 rgba(27,26,25,160)（半透明保留、跟随主题）。
    "border: 1px solid rgba(255,255,255,45);",
    "background: rgba(255,255,255,26);",
    "color: rgba(255,255,255,190);",
    "background-color: rgba(255,255,255,200);",
)


def test_light_and_dark_token_tables_have_same_keys():
    from app.core.qt.ui_theme import DARK, LIGHT
    assert set(LIGHT) == set(DARK), LIGHT.keys() ^ DARK.keys()


def test_theme_translate_resolves_every_new_token_by_name(qapp):
    """13 个新令牌都要能按名字解析到本主题的色值。

    按色值反查只能 1:1，#FFFFFF 这类被多个令牌复用的色值反查不出是哪个，
    所以深色下必须走令牌名解析（@bubble-bg 这种）。
    """
    from app.core.qt.ui_theme import DARK, LIGHT
    from app.ui.theme_manager import install_theme

    manager = install_theme("dark")
    try:
        for key in NEW_TOKENS:
            assert manager.translate("color: @%s;" % key) == "color: %s;" % DARK[key], key
        manager.set_mode("light")
        for key in NEW_TOKENS:
            assert manager.translate("color: @%s;" % key) == "color: %s;" % LIGHT[key], key
    finally:
        install_theme("light")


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


def test_theme_translate_maps_new_tokens_and_rgba(qapp):
    """令牌色值的十六进制反查照旧，rgba 不命中唯一令牌时不换色。"""
    from app.core.qt.ui_theme import DARK, LIGHT
    from app.ui.theme_manager import install_theme

    manager = install_theme("dark")
    try:
        css = (f"color: {LIGHT['bubble-bg']}; "
               f"background: {LIGHT['input-focus-bg']}; "
               "background: rgba(255,255,255,242);")
        assert manager.translate(css) == (
            "color: %s; background: %s; background: rgba(255,255,255,242);"
            % (DARK["card"], DARK["input-focus-bg"]))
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


def test_danger_token_exists_in_both_themes(qapp):
    """danger 是给按钮语义用的红色令牌，两张表都要有。"""
    from app.core.qt.ui_theme import DARK, LIGHT
    from app.ui.theme_manager import install_theme

    assert LIGHT["danger"] == "#B34248"
    assert DARK["danger"] == "#F29C9E"

    manager = install_theme("dark")
    try:
        assert manager.translate("border-color: @danger;") == "border-color: %s;" % DARK["danger"]
    finally:
        install_theme("light")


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


def test_werewolf_dialog_card_qss_follows_theme(qapp):
    """狼人杀卡片对话框：深色下底色变深，文字必须一起变浅。

    之前底色被主题改深、文字还是深灰，浅底浅字反过来也看不清。
    """
    from app.core.qt.ui_theme import DARK
    from app.ui.games.werewolf_window import _DIALOG_CARD_QSS
    from app.ui.theme_manager import install_theme

    manager = install_theme("dark")
    try:
        dark_qss = manager.translate(_DIALOG_CARD_QSS).lower()
    finally:
        install_theme("light")

    assert DARK["dialog-text"].lower() in dark_qss, "对话框文字没跟着主题变浅"
    assert DARK["dialog-sub"].lower() in dark_qss
    assert "#4a4a5e" not in dark_qss, "还留着深灰文字，深色下压深底看不清"


def test_console_accent_states_use_theme_bg_for_text():
    """控制台选中态是浅玫瑰底，白字压在上面看不清。

    底色用 var(--accent)，字色改成 var(--bg)：浅色主题是深底浅字，
    深色主题是浅底深字，两边都跟主题走。
    """
    html = (ROOT / "app/modules/console/static/dashboard.html").read_text("utf-8")
    assert (".pg-btns button.active{background:var(--accent);border-color:var(--accent);"
            "color:var(--bg);") in html
    assert (".set-toggle-grid .set-chip.on{background:var(--accent);border-color:var(--accent);"
            "color:var(--bg);") in html


def test_bubble_geometry_never_exceeds_window():
    from app.ui.pet_window import bubble_geometry

    width, x = bubble_geometry(400, 477)
    assert width <= 400 - 24, "气泡比窗口还宽，会被裁掉"
    assert x >= 0, "左边距不能是负数（负数 = 左边被切）"

    width, x = bubble_geometry(400, 120)
    assert width == 120
    assert x == (400 - 120) // 2


@pytest.fixture
def pet_window(qapp, tmp_path):
    """真桌宠窗（空 sprite 目录 → 渲染器降级，不碰真实素材）。"""
    from app.core.pet_control import unregister_poke_handler
    from app.ui.pet_window import PetWindow

    pet = PetWindow(tmp_path, fallback_image=None, scale=0.4)
    yield pet
    unregister_poke_handler(pet._emit_pat_from_console)
    pet.close()
    pet.deleteLater()   # 别在进程里留下隐藏的顶层 QWidget


def test_bubble_geometry_never_exceeds_narrow_window():
    """极窄窗时上限也不能超过窗宽本身（否则照样被裁）。"""
    from app.ui.pet_window import bubble_geometry

    width, x = bubble_geometry(60, 200)
    assert width <= 60, "极窄窗也不能越界"
    assert x >= 0, "左边距不能是负数"


def test_bubble_stays_inside_pet_window(pet_window):
    """气泡是桌宠窗的子控件，比窗宽的部分会被父窗裁掉。

    38 个中文字的气泡原本宽 477px，桌宠窗只有 400px，长台词只剩中间一条。
    """
    pet = pet_window
    win_w = pet._window_size.width()

    pet.show_bubble("短")
    short_h = pet._bubble_label.height()

    pet.show_bubble("这是一段用来测试气泡限宽换行的中文台词" * 2)   # 19 字 × 2 = 38 字
    geo = pet._bubble_label.geometry()
    assert geo.left() >= 0, "气泡左边被切掉了"
    assert geo.right() < win_w, "气泡比桌宠窗还宽，会被裁掉"
    assert pet._bubble_label.wordWrap(), "气泡没开换行"
    assert pet._bubble_label.height() > short_h, "长台词没有折行"


def test_streaming_bubble_stays_inside_pet_window(pet_window):
    """流式气泡允许 120 字，同样不能超出桌宠窗。"""
    pet = pet_window
    win_w = pet._window_size.width()

    pet.show_streaming_bubble("流" * 120)
    geo = pet._bubble_label.geometry()
    assert geo.left() >= 0, "气泡左边被切掉了"
    assert geo.right() < win_w, "流式气泡比桌宠窗还宽，会被裁掉"


def test_game_fit_helpers_shrink_to_available_height():
    from app.ui.games.fit import fit_cell, fit_window_height

    # 1366×768 @125% → 可用逻辑高度约 614
    assert fit_cell(614, chrome=220) < 28, "小屏上格子必须缩小"
    assert fit_cell(2000, chrome=220) == 28, "大屏保持原尺寸"
    assert fit_cell(300, chrome=220) >= 20, "再小也不能低于下限"

    assert fit_window_height(614, 920) <= 614
    assert fit_window_height(1000, 720) == 720


def test_game_windows_do_not_hardcode_height():
    """源码里必须出现 fit_window_height（防止又写死窗口高度）。

    这条是防退化的护栏：真正验证「装得下 / 不回退」的是下面两条几何用例。
    """
    for name in ("gomoku_window.py", "xiangqi_window.py", "werewolf_window.py"):
        src = (ROOT / "app/ui/games" / name).read_text("utf-8")
        assert "fit_window_height" in src, f"{name} 又开始写死窗口高度了"


def test_game_windows_keep_full_size_on_large_screen(monkeypatch, qapp):
    """大屏上不能把棋盘缩到最小档。

    矮屏用例只验证「装得下」，把象棋的 cell_max 从 40 改成 28 它照样是绿的；
    这里再补一档大屏：象棋回到 40 格，五子棋回到 28 格，窗口保持原高度。
    """
    from app.ui.games import fit

    monkeypatch.setattr(fit, "available_height", lambda: 2000)

    from app.ui.games.gomoku_window import GomokuWindow
    from app.ui.games.xiangqi_window import XiangqiWindow
    from app.ui.games.werewolf_window import WerewolfWindow

    made = []
    try:
        gomoku = GomokuWindow()
        xiangqi = XiangqiWindow()
        werewolf = WerewolfWindow()
        made.extend((gomoku, xiangqi, werewolf))
        for win in made:
            win.show()
        qapp.processEvents()

        assert gomoku.height() == 720, "大屏上五子棋窗口不该变矮"
        assert gomoku.board.cell == 28, "五子棋大屏上不该缩格子"

        assert xiangqi.height() == 720, "大屏上象棋窗口不该变矮"
        assert xiangqi.board.cell == 40, "象棋大屏上格子必须回到 40，否则棋盘缩成小屏样"
        assert xiangqi.board.height() == 404, "象棋大屏上棋盘高度不对"
        # 走法面板下限跟着棋盘高度走：棋盘 404 时面板下限是 404（不是写死的 420），
        # 实际渲染 417px，比改前少 3px，这是有意取舍（面板不该把窗口撑得比棋盘高）
        assert xiangqi.history_lbl.minimumHeight() == 404
        # 渲染高度 = 窗口剩下的空间，具体像素跟本机字体有关（作者机器上是 417，
        # 换台机器就不一样）。这里守住的是它要护的那条：面板的高度由棋盘高度
        # 决定，而不是反过来把窗口撑高 —— 所以高度贴着下限（余量留给标题与
        # 内边距），不写死像素。
        assert 404 <= xiangqi.history_lbl.height() <= 404 + 60, (
            "走法面板的高度离棋盘高度太远：%s" % xiangqi.history_lbl.height())

        assert werewolf.height() == 920, "大屏上狼人杀窗口不该变矮"
        assert werewolf.feed.height() == 330, "大屏上发言区应保持满高"
    finally:
        for win in made:
            win.close()
            win.deleteLater()


def test_game_windows_fit_in_short_screen(monkeypatch, qapp):
    """1366×768 @125% → 可用逻辑高度约 614。

    窗口高度不能超过可用高度，否则底部按钮直接被挤出屏幕看不见。
    """
    from app.ui.games import fit

    monkeypatch.setattr(fit, "available_height", lambda: 614)

    from app.ui.games.gomoku_window import GomokuWindow
    from app.ui.games.xiangqi_window import XiangqiWindow
    from app.ui.games.werewolf_window import WerewolfWindow

    def _bottom_inside(win, wid):
        """控件底边是否还在窗口内（换算成窗口坐标）"""
        return wid.mapTo(win, wid.rect().bottomLeft()).y() <= win.height()

    made = []
    try:
        for cls in (GomokuWindow, XiangqiWindow, WerewolfWindow):
            win = cls()
            win.show()
            qapp.processEvents()
            made.append(win)
            assert win.height() <= 614, f"{cls.__name__} 比屏幕还高，底部按钮看不见"

        assert _bottom_inside(made[0], made[0].btn_again), "五子棋底部按钮被切掉了"
        assert _bottom_inside(made[1], made[1].btn_again), "象棋底部按钮被切掉了"
        assert _bottom_inside(made[2], made[2].action_box), "狼人杀操作区被切掉了"
    finally:
        for win in made:
            win.close()
            win.deleteLater()


def test_bubble_tail_is_centered_under_bubble(pet_window):
    """尖角要居中贴在气泡底边。

    尖角是带 pixmap 的 QLabel：首次显示前 width() 还是 QLabel 默认的 100，
    按它居中会让尖角比气泡中心左偏 41.5px（截图里尖角落在气泡底边左侧 1/3 处）。
    """
    pet = pet_window
    pet.show_bubble("这是一段用来测试气泡限宽换行的中文台词" * 2)
    bubble = pet._bubble_label.geometry()
    tail = pet._bubble_tail.geometry()
    bubble_center = bubble.left() + bubble.width() / 2
    tail_center = tail.left() + tail.width() / 2
    assert abs(bubble_center - tail_center) <= 2, (
        "尖角没居中在气泡底边：气泡中心 %.1f，尖角中心 %.1f" % (bubble_center, tail_center))


# ---------------------------------------------------------------------------
# 对比度回归：两个主题下，气泡与死座的文字对底色都要 ≥ 4.5:1（WCAG AA 正文）
# ---------------------------------------------------------------------------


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


def _dominant_color(image) -> str:
    """取一张图里出现最多的颜色（气泡底色；文字像素是少数）。"""
    counts = {}
    for y in range(image.height()):
        for x in range(image.width()):
            name = image.pixelColor(x, y).name().lower()
            counts[name] = counts.get(name, 0) + 1
    return max(counts, key=counts.get)


def _effective_text_color(label) -> str:
    """取标签生效样式表里的文字色（主题已把 @令牌 解析成实色）。"""
    match = re.search(r"color:\s*(#[0-9a-fA-F]{6})", label.styleSheet())
    assert match, f"标签样式表里没有生效的文字色：{label.styleSheet()!r}"
    return match.group(1).lower()


def test_werewolf_bubbles_and_dead_seat_meet_contrast(qapp):
    """狼人杀四种气泡 + 死座：两个主题下文字对底色的对比度都要 ≥ 4.5:1。

    气泡底色跟主题走之后，文字色也必须跟主题 —— 否则深色下就是深字压深底
    （之前 msg_plain 标题只有 1.99:1）。口径与人工验收一致：
    底色取真实渲染像素的众数，文字取生效样式表里的色值。
    """
    from app.core.qt.qt_compat import QFrame, QLabel
    from app.ui.games.werewolf_window import WerewolfWindow
    from app.ui.theme_manager import install_theme

    try:
        for mode in ("light", "dark"):
            install_theme(mode)
            win = WerewolfWindow()
            win.show()
            qapp.processEvents()
            try:
                for kind, who in (("host", "上帝"), ("wolf", "狼人"),
                                  ("private", "夜晚"), ("plain", "村民")):
                    win._append_message(kind, who, "这是一条用来测对比度的发言")
                qapp.processEvents()

                boxes = {}
                for box in win.feed.findChildren(QFrame):
                    if box.objectName().startswith("msg_"):
                        boxes[box.objectName()] = box    # 同名取最后一个
                assert set(boxes) == {"msg_host", "msg_wolf", "msg_private", "msg_plain"}

                for name, box in sorted(boxes.items()):
                    bg = _dominant_color(box.grab().toImage())
                    labels = box.findChildren(QLabel)
                    assert len(labels) == 2, f"{name} 里的文字标签数不对"
                    for label in labels:
                        fg = _effective_text_color(label)
                        ratio = _contrast_ratio(fg, bg)
                        assert ratio >= 4.5, (
                            f"{mode} 主题 {name} 的文字 {fg} 压底色 {bg} 只有 {ratio:.2f}:1")

                # 死座：底色与座位号、名字的对比度
                win._on_state({
                    "day": 1, "self_seat": 0, "sheriff": None,
                    "seats": [{"seat": i, "name": f"玩家{i}", "alive": i != 3,
                               "role": "villager"} for i in range(9)],
                })
                qapp.processEvents()
                dead = win._seats[3]
                bg = _dominant_color(dead.grab().toImage())
                name_lbl, role_lbl, top_lbl = win._seat_role[3]
                for label in (top_lbl, name_lbl):
                    fg = _effective_text_color(label)
                    ratio = _contrast_ratio(fg, bg)
                    assert ratio >= 4.5, (
                        f"{mode} 主题死座的文字 {fg} 压底色 {bg} 只有 {ratio:.2f}:1")
            finally:
                win.close()
                win.deleteLater()
    finally:
        install_theme("light")


# ---------------------------------------------------------------------------
# 控制台概览卡：容器在会话记录页里（不带 hidden），页面只展示前 4 张
# ---------------------------------------------------------------------------


def _strip_css_comments(css: str) -> str:
    """剥掉 CSS 注释。

    不剥的话，注释里残留的选择器会被当成真规则：规则删了、注释还留着，
    护栏就假绿。
    """
    return re.sub(r"/\*.*?\*/", "", css, flags=re.S)


def _read_css_block(css: str, start: int):
    """读 start 之后第一个 "{" 对应的块，返回 (块内容, 结束下标)。"""
    depth = 1
    out = []
    i = start
    while i < len(css):
        ch = css[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return "".join(out), i + 1
        out.append(ch)
        i += 1
    return "".join(out), len(css)


def _css_rules(css: str, in_media: bool = False):
    """把 CSS 拆成 (选择器, 声明块, 是否在 @media/@supports 条件块里)。

    顶层规则 in_media=False；@media(max-width:...) 里的规则 in_media=True ——
    窄屏才生效的规则不算全局规则。
    """
    css = _strip_css_comments(css)
    buf = []
    i = 0
    while i < len(css):
        ch = css[i]
        if ch == "{":
            selector = "".join(buf).strip()
            buf = []
            body, i = _read_css_block(css, i + 1)
            if selector.startswith("@"):
                nested = selector.lower().startswith(("@media", "@supports", "@container"))
                yield from _css_rules(body, in_media or nested)
            else:
                yield selector, body, in_media
            continue
        if ch == "}":
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1


def _html_css(html: str) -> str:
    """取出 HTML 里内联 <style> 块的内容。"""
    return "\n".join(re.findall(r"<style[^>]*>(.*?)</style>", html, re.S))


def _console_css() -> str:
    """控制台的两处 CSS 一起返回：外部样式表 + dashboard.html 的内联 <style>。

    Task 5 复审：等价写法会假红卡 CI → 改成结构化判定
    （依据：progress.md 第 29 行「Task 5 re-review residuals」第 5、6 条）。
    规则写在 companion.css 还是内联 <style> 里都不该让护栏假红，所以两处都扫。
    """
    static = ROOT / "app/modules/console/static"
    html = (static / "dashboard.html").read_text("utf-8")
    return "\n".join([
        (static / "companion.css").read_text("utf-8"),
        _html_css(html),
    ])


def _has_class_token(selector: str, name: str) -> bool:
    """选择器里有没有这个 class token。

    不能用子串匹配：.stats-grid 是另一个 class，不该被 .stats 命中，
    否则容器改名后护栏会假绿。
    """
    return re.search(r"\." + re.escape(name) + r"(?![\w-])", selector) is not None


def _matches_stats_container(selector: str) -> bool:
    """选择器有没有命中概览卡容器。

    容器同时带 class="stats" 和 id="stats"（dashboard.html:791），
    两种写法都要认：只认 class 的话，规则改写成 #stats 就成了假红。
    """
    if _has_class_token(selector, "stats"):
        return True
    return re.search(r"#" + re.escape("stats") + r"(?![\w-])", selector) is not None


def _stat_card_hidden_rules(css: str):
    """找「.stats 容器里第 5 个起的概览卡要藏掉」的规则。

    Task 5 复审：等价写法会假红卡 CI → 改成结构化判定
    （依据：progress.md 第 29 行「Task 5 re-review residuals」第 5 条）。
    判定口径 = 命中概览卡容器 + 命中第 5 个子元素 + display:none，
    所以 .stats .stat:nth-child(n+5)、.stats>div:nth-child(n+5)、
    .stats div:nth-child(n+5)、.stats .stat:nth-of-type(n+5)、DISPLAY:NONE 都算命中。
    容器同时有 id="stats"，写成 #stats 也要算命中（等价写法不假红）；
    @media 里的规则只在窄屏生效，不算全局 4 卡规则。
    """
    rules = []
    for selector, body, in_media in _css_rules(css):
        if in_media:
            continue
        if not _matches_stats_container(selector):
            continue
        if not re.search(r":nth-(?:child|of-type)\(\s*n\s*\+\s*5\s*\)", selector):
            continue
        if not re.search(r"display\s*:\s*none", body, re.I):
            continue
        rules.append(selector)
    return rules


def _runs_view_hidden_rules(css: str):
    """找「概览条只在会话记录页出现、其余视图藏掉」的规则。

    Task 5 复审：规则挪进 companion.css 会假红 → 两处 CSS 一起扫
    （依据：progress.md 第 29 行「Task 5 re-review residuals」第 6 条）。
    """
    rules = []
    for selector, body, in_media in _css_rules(css):
        if in_media:
            continue
        if not re.search(r"body\[data-view\]", selector):
            continue
        if not re.search(r":not\(\s*\[data-view\s*=\s*[\"']runs[\"']\s*\]\s*\)", selector):
            continue
        if not _matches_stats_container(selector):
            continue
        if not re.search(r"display\s*:\s*none", body, re.I):
            continue
        rules.append(selector)
    return rules


def _tag_attrs(tag: str):
    """取标签的属性名集合（不带值的 hidden 这类也要认出来）。"""
    body = re.sub(r"^<[A-Za-z][-\w:]*", "", tag).rstrip(">").rstrip("/")
    names = []
    for token in re.findall(r"[^\s=]+(?:\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s\"'>]+))?", body):
        names.append(token.split("=")[0].strip().lower())
    return set(names)


def test_overview_cards_live_inside_the_runs_view():
    """概览卡容器要落在会话记录页里，而且标签上不能带 hidden 属性。

    不用 '<div id="stats" hidden>' 这种字面量比对：写成 <div hidden id="stats">
    或 <div id="stats" class="stats" hidden> 就漏判了，这里解析属性来判。
    """
    html = (ROOT / "app/modules/console/static/dashboard.html").read_text("utf-8")
    runs_start = html.index('<div class="view" id="view-runs">')
    runs_end = html.index('<div class="view" id="view-cost">')
    runs = html[runs_start:runs_end]

    tags = re.findall(r"<div[^>]*?\sid=\"stats\"[^>]*>", runs)
    assert tags, "概览卡容器不在会话记录页里"
    for tag in tags:
        assert "hidden" not in _tag_attrs(tag), \
            "概览卡容器还带着 hidden 属性，永远不显示：%s" % tag


def test_overview_cards_sit_above_the_runs_master_detail():
    """概览卡排在会话两栏面板上面，不能挤进列表/详情两栏内部。"""
    html = (ROOT / "app/modules/console/static/dashboard.html").read_text("utf-8")
    runs_start = html.index('<div class="view" id="view-runs">')
    runs_end = html.index('<div class="view" id="view-cost">')
    runs = html[runs_start:runs_end]
    assert runs.index('id="stats"') < runs.index(
        '<div class="sessions panel surface-master-detail">'), \
        "概览卡要排在会话两栏面板上面"


def test_overview_cards_show_only_first_four():
    """会话记录页只展示前 4 张概览卡，第 5 张起要被 CSS 藏掉。

    这是 11-04 有意的取舍（运行指标不上首屏），不是可以随手删掉的遗留规则，
    所以这里断言"规则存在"。按结构判断，不做精确字符串匹配：等价写法都算命中，
    规则挪进 dashboard.html 的内联 <style> 也不算丢。
    """
    hidden_rules = _stat_card_hidden_rules(_console_css())
    assert hidden_rules, ("没有规则藏掉第 5 张起的概览卡，页面会显示全部 8 张"
                              "（@media 里的窄屏规则不算全局规则）")


def test_overview_cards_only_show_on_the_runs_view():
    """概览只在会话记录页出现：其余视图要把概览条整体藏掉。

    规则挪进 companion.css 也不能丢，所以两处 CSS 一起扫。
    """
    hidden_rules = _runs_view_hidden_rules(_console_css())
    assert hidden_rules, ("概览只在会话记录页出现的规则不能丢"
                              "（@media 里的窄屏规则不算全局规则）")


# ---------------------------------------------------------------------------
# 会话记录列表：定时重绘不能抢滚动位置
# ---------------------------------------------------------------------------


def test_run_list_keeps_scroll_position():
    """会话列表每 5 秒重绘一次，重绘不能把用户拽回顶部。

    之前 renderRunList() 每次都执行 box.scrollTop=0 —— 用户翻到第 3 条，
    下一次刷新就把他拽回顶部，历史翻不动。收件箱的 renderInboxList() 早就
    保留了位置，同一个应用两套行为。

    口径：条目集合没变就把原滚动位置写回去；集合变了（换筛选 / 翻页 /
    新会话插进来）才回到顶部。集合用条目 id 拼签名来判定，不能只看条数。

    判定标准（plan Task 6 Step 1 口径）：不允许「无条件归零」；
    条件归零（if(!keepScroll) box.scrollTop=0;）本身是合法的；
    并且要「先记位置 → 换内容 → 再写回」。
    """
    html = (ROOT / "app/modules/console/static/dashboard.html").read_text("utf-8")
    body = html[html.index("function renderRunList()"):]
    body = body[:body.index("function pickStreamText(")]

    # 无条件归零不能再出现：条件归零（三元或 if）才允许
    for match in re.finditer(r"box\.scrollTop\s*=\s*0\b", body):
        start = body.rfind("\n", 0, match.start()) + 1
        end = body.find("\n", match.end())
        stmt = body[start:end if end > 0 else len(body)]
        assert "if(" in stmt or "?" in stmt, \
            "有无条件归零的滚动位置赋值：%s" % stmt.strip()

    # 签名按条目 id 拼：条数一样但内容换了，也得当成集合变了
    assert re.search(r"signatureKey\s*=[^;\n]*\.map\(\s*\w+\s*=>\s*\w+\.id\s*\)", body), \
        "条目集合签名要按条目 id 拼，不能只看条数"

    # 顺序：先记位置 → 再换内容 → 最后写回位置
    scroll_at = [m.start() for m in re.finditer(r"box\.scrollTop", body)]
    inner_at = [m.start() for m in re.finditer(r"box\.innerHTML", body)]
    assert len(scroll_at) >= 2, "滚动位置要一读一写，只有一处说明没写回去"
    assert scroll_at[0] < inner_at[0], "得先记住滚动位置再换列表内容"
    assert scroll_at[-1] > inner_at[-1], "换完内容再把滚动位置写回去"


# ---------------------------------------------------------------------------
# 邮件：加载失败要上顶栏（P0-6）
# ---------------------------------------------------------------------------


def _mail_js() -> str:
    return (ROOT / "app/modules/console/static/mail.js").read_text("utf-8")


def _mail_handler(js: str, start: str, end: str) -> str:
    """截 mail.js 里两个标记之间的代码段。"""
    begin = js.index(start)
    stop = js.index(end, begin)
    return js[begin:stop]


def test_mail_errors_reach_the_visible_status_bar():
    """邮件加载失败时，错误要落到顶栏可见的 #mailStatus。

    之前 mailNotice 的默认落点是 mailAccountResult，而那个元素在默认隐藏的
    #mailAccountPanel 里：邮箱已连接时错误完全看不见，用户只看到列表空着，
    分不清是同步失败还是真没信。
    """
    js = _mail_js()
    assert 'mailNotice(message,target="mailStatus")' in js, \
        "错误默认要写到顶栏可见的 #mailStatus"
    assert 'mailNotice(message,target="mailAccountResult")' not in js, \
        "默认落点还是隐藏的账号面板"


def test_mail_load_failure_uses_the_default_visible_landing_point():
    """loadMail 的兜底提示走默认落点（顶栏），别再指定隐藏面板。"""
    js = _mail_js()
    block = _mail_handler(js, "async function loadMail()", "function mailState(")
    calls = re.findall(r"mailNotice\(([^;]*)\);", block)
    assert calls, "loadMail 里没有提示调用"
    for call in calls:
        assert '"mailAccountResult"' not in call, \
            "加载失败的错误要上顶栏，不能落进隐藏的账号面板：%s" % call


def test_mail_sync_failure_lands_on_the_visible_status_bar():
    """顶栏「同步」按钮的失败提示也要留在顶栏。"""
    js = _mail_js()
    block = _mail_handler(js, 'document.getElementById("mailSync")',
                          'document.getElementById("mailDisconnect")')
    calls = re.findall(r"mailNotice\(([^;]*)\);", block)
    assert calls, "同步按钮的提示调用没找到"
    for call in calls:
        assert '"mailAccountResult"' not in call, \
            "同步失败要上顶栏，不能落进隐藏的账号面板：%s" % call


def test_mail_account_prompts_keep_the_account_panel_landing_point():
    """账号面板里的提示留在面板自己的落点上（显式传 mailAccountResult）。

    面板提示跟着默认落点跑到顶栏，等于把「连接已保存」「正在测试登录」这类
    上下文消息说到了不相干的地方。
    """
    js = _mail_js()
    handlers = (
        ("保存连接", "accountForm.onsubmit", 'document.getElementById("mailTest")'),
        ("测试收发登录", 'document.getElementById("mailTest")',
         'document.getElementById("mailSync")'),
        ("断开邮箱", 'document.getElementById("mailDisconnect")',
         'document.getElementById("mailFolder")'),
    )
    for name, start, end in handlers:
        block = _mail_handler(js, start, end)
        calls = re.findall(r"mailNotice\(([^;]*)\);", block)
        assert calls, "%s 的提示调用没找到（源结构变了？）" % name
        for call in calls:
            assert '"mailAccountResult"' in call, \
                "%s 的提示要用显式落点 mailAccountResult：%s" % (name, call)


def test_mail_status_recovers_after_a_failed_load():
    """错误写上顶栏后，下一次成功加载要能回到同步状态（错误态清掉）。

    只把错误写进去不够：恢复后「最近同步 …」不能继续顶着红色。
    """
    js = _mail_js()
    block = _mail_handler(js, "async function loadMail()", "function mailState(")
    toggles = re.findall(r'classList\.toggle\("warn",\s*([^)]*)\)', block)
    assert toggles, "loadMail 没有重置顶栏的错误态"
    assert any("status.error" in t for t in toggles), \
        "顶栏错误态要由 status.error 决定，否则成功加载后错误色会一直挂着"


def test_mail_status_error_stands_out_in_the_top_bar():
    """顶栏的错误提示要看得出来：单独一条样式，且用 CSS 变量。"""
    css = (ROOT / "app/modules/console/static/companion.css").read_text("utf-8")
    rules = re.findall(r"#mailStatus[^{}]*\.warn[^{}]*\{([^{}]*)\}", css)
    assert rules, "顶栏状态没有错误态样式，错误写上去了也看不出来"
    for body in rules:
        assert "var(--" in body, "错误态样式要用 CSS 变量：%s" % body
        assert not re.search(r"#[0-9a-fA-F]{3,8}", body), \
            "错误态样式不能写死色值：%s" % body


def test_mail_visible_errors_are_wrapped_in_chinese():
    """可见文案不能直接甩原始 message：那是英文原文或裸 API 路径。

    公共 api() 抛的是「路径 + 状态码」（dashboard.html 的 api()），
    网络层失败抛的是浏览器原文 Failed to fetch —— 这两个字符串改前写在
    隐藏面板里没人看见，落到顶栏后必须先包成中文。
    """
    js = _mail_js()
    assert "function mailErrorText(" in js, "缺少中文错误包装函数"
    start = js.index("function mailErrorText(")
    end = js.index("\nfunction ", start + 10)
    helper = js[start:end]
    assert "无法连接本机邮件服务" in helper, "网络层失败要给中文说法"
    assert "HTTP " in helper, "HTTP 失败要保留状态码"
    assert re.search(r"api\\?/", helper), "裸 API 路径要识别出来，不能原样显示"
    outside = js[:start] + js[end:]
    for match in re.finditer(r"(?<![\w.])(?:e|error)\.message\b", outside):
        raise AssertionError("可见文案里还有原始 message：%s" % match.group(0))


def test_mail_read_status_notice_is_not_overwritten_immediately():
    """已读状态没保存成功的提示要写在同步状态之后，否则写完就被覆盖。"""
    js = _mail_js()
    block = _mail_handler(js, "async function openMail(", "function mailboxAddress(")
    notice_at = block.find("mailNotice(readNotice)")
    sync_at = block.find("await loadMail();")
    assert notice_at >= 0, "没找到已读状态提示的落点"
    assert sync_at >= 0, "没找到同步状态刷新"
    assert notice_at > sync_at, "提示要写在同步状态之后，否则会被立刻覆盖"


def test_mail_notice_is_not_silent_when_the_target_is_missing():
    """落点元素缺失要出声：静默吞掉比抛错更难排查。"""
    js = _mail_js()
    block = _mail_handler(js, "function mailNotice(", "function mailErrorText(")
    assert "console.warn" in block, "落点元素缺失时要 console.warn，不能静默 return"

def test_stat_card_guard_survives_equivalent_writings():
    """护栏既不能被等价写法卡红，也不能被注释和 @media 骗绿。

    Task 6 复审留的 3 条 Minor：
      1. 容器同时带 id="stats"（dashboard.html:791），写成 #stats 也要算命中；
      2. 注释里残留的选择器不算规则（规则删了、注释还在 → 不能假绿）；
      3. @media(max-width:760px) 里的规则只在窄屏生效，不算全局 4 卡规则。
    """
    assert _stat_card_hidden_rules("#stats .stat:nth-child(n+5){display:none}"), \
        "id 形式的等价写法也该命中"
    # 规则被整条注释掉（规则删了、注释还留着）：旧解析器把注释里的 {} 当成规则
    assert not _stat_card_hidden_rules(
        "/* .stats .stat:nth-child(n+5){display:none} */"), \
        "注释掉的规则被当成了真规则"
    # 注释并进下一条规则的选择器：下一条带 display:none 时同样会假绿
    assert not _stat_card_hidden_rules(
        "/* .stats .stat:nth-child(n+5) */\n.other{display:none}"), \
        "注释里的选择器被并进了下一条规则"
    assert not _stat_card_hidden_rules(
        "@media(max-width:760px){.stats .stat:nth-child(n+5){display:none}}"), \
        "窄屏才生效的规则被当成了全局规则"

# ---------------------------------------------------------------------------
# Task 8：Qt 侧配色副本收口（旧紫渐变 / Tailwind 灰蓝 → 界面令牌）
# ---------------------------------------------------------------------------


#: 本轮（含修复轮 1）清掉的旧配色副本：旧紫渐变 + Tailwind 灰蓝 + 各窗口本地副本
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

#: 记忆分类色（语义色板）：留在原地是故意的，扫描时要放过
MEMORY_CATEGORY_KEEP = (
    "#be185d", "#fce7f3", "#fbcfe8", "#1d4ed8", "#dbeafe", "#bfdbfe",
    "#b45309", "#fef3c7", "#fde68a", "#047857", "#d1fae5", "#a7f3d0",
    "#6d28d9", "#ede9fe", "#ddd6fe", "#0e7490", "#cffafe", "#a5f3fc",
    "#475569", "#f1f5f9", "#e2e8f0",
)

#: 本轮收口的全部文件 → 该文件里允许保留的语义色（空 = 不许留旧配色）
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


def test_role_accent_token_is_unique_and_disjoint():
    """角色标签色必须是新令牌：表内唯一、两表不重叠。

    表内唯一：同一个色值被两个令牌共用时，深色反查会取错令牌。
    两表不重叠：令牌解析先于十六进制反查，重叠的色值会被二次改写。
    """
    from app.core.qt.ui_theme import DARK, LIGHT

    assert "role-accent" in LIGHT, "浅色表缺 role-accent"
    assert "role-accent" in DARK, "深色表缺 role-accent"
    for table in (LIGHT, DARK):
        values = [v.lower() for v in table.values()]
        assert values.count(table["role-accent"].lower()) == 1, "role-accent 与别的令牌同值"
    assert not ({v.lower() for v in LIGHT.values()}
                & {v.lower() for v in DARK.values()}), "两张表的色值集合重叠了"


def test_werewolf_role_label_meets_contrast(qapp):
    """角色标签色在两个主题下压各种座位底色都要 ≥ 4.5:1。

    旧的角色紫在浅色底上只有 3.34:1，压在「自己座位」的玫瑰底上更低。
    """
    from app.ui.games.werewolf_window import WerewolfWindow
    from app.ui.theme_manager import install_theme

    try:
        for mode in ("light", "dark"):
            install_theme(mode)
            win = WerewolfWindow()
            win.show()
            qapp.processEvents()
            try:
                win._on_state({
                    "day": 1, "self_seat": 0, "sheriff": None,
                    "seats": [{"seat": i, "name": f"玩家{i}", "alive": i != 3,
                               "role": "villager"} for i in range(9)],
                })
                qapp.processEvents()

                # 0 = 自己（accent 底）、1 = 普通座位（对话框底）、3 = 死座（沉底）
                for seat in (0, 1, 3):
                    frame = win._seats[seat]
                    bg = _dominant_color(frame.grab().toImage())
                    role_lbl = win._seat_role[seat][1]
                    fg = _effective_text_color(role_lbl)
                    ratio = _contrast_ratio(fg, bg)
                    assert ratio >= 4.5, (
                        f"{mode} 主题 {seat} 号座位的角色标签 {fg} 压底色 {bg} "
                        f"只有 {ratio:.2f}:1")
            finally:
                win.close()
                win.deleteLater()
    finally:
        install_theme("light")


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


def test_game_window_buttons_use_theme_tokens(qapp):
    """三个游戏窗口的主按钮 / 危险按钮走令牌，不再用旧紫渐变。"""
    from app.ui.games.gomoku_window import _GOMOKU_QSS
    from app.ui.games.xiangqi_window import _XQ_QSS
    from app.ui.games.werewolf_window import _WW_QSS

    for qss in (_GOMOKU_QSS, _XQ_QSS, _WW_QSS):
        assert "qlineargradient" not in qss, "主按钮还在用旧紫渐变"
        assert "@accent" in qss, "主按钮没有走 @accent"
        assert "@danger" in qss, "危险按钮没有走 @danger"

# ---------------------------------------------------------------------------
# Task 9：Web 侧死变量与断点收口（控制台静态页）
# ---------------------------------------------------------------------------

CONSOLE_STATIC = ROOT / "app/modules/console/static"


def _console_html() -> str:
    return (CONSOLE_STATIC / "dashboard.html").read_text("utf-8")


def _console_inline_css() -> str:
    """dashboard.html 内联 <style> 的内容（不含后面的 link 标签）。"""
    html = _console_html()
    return html[: html.index("</style>")]


def _companion_css() -> str:
    return (CONSOLE_STATIC / "companion.css").read_text("utf-8")


def _css_rule(css: str, selector: str) -> str:
    """取一条规则（含选择器）的原文；找不到返回空串。"""
    start = css.find(selector + "{")
    if start < 0:
        return ""
    end = css.find("}", start)
    return css[start:end + 1]


def _css_rule_by_prefix(css: str, prefix: str) -> str:
    """取「选择器以 prefix 开头」的第一条规则原文。

    选择器换行写的时候（比如焦点环那一串）按整串 find 不到，只能按前缀定位。
    """
    at = css.find(prefix)
    if at < 0:
        return ""
    start = css.find("{", at)
    end = css.find("}", start)
    return css[at:end + 1]


def _css_block(css: str, header: str) -> str:
    """取一个 @media 块（按花括号配对），含头部。"""
    start = css.index(header)
    open_at = css.index("{", start)
    depth = 0
    for index in range(open_at, len(css)):
        if css[index] == "{":
            depth += 1
        elif css[index] == "}":
            depth -= 1
            if depth == 0:
                return css[start:index + 1]
    return css[start:]


def test_console_inline_root_does_not_redefine_theme_tokens():
    """内联 :root 只许留 theme.css 不提供的变量（当前只有 --skeleton-hi）。

    /static/theme.css 在内联 <style> 之后加载，同优先级下后者赢 ——
    内联里再写一遍令牌表里的键就是死代码：改了不生效，还让人以为改的是真源。
    """
    from app.core.qt.ui_theme import DARK, LIGHT

    inline = set(re.findall(r"(--[a-z0-9-]+)\s*:", _console_inline_css()))
    clash = sorted(v for v in inline if v.lstrip("-") in set(LIGHT) | set(DARK))
    assert not clash, f"内联 :root 又定义了令牌表的变量：{clash}"


def test_console_inline_root_keeps_skeleton_highlight():
    """--skeleton-hi 只有内联 :root 定义过，删了骨架屏渐变就成了空值。"""
    css = _console_inline_css()
    assert "--skeleton-hi" in css, "骨架屏高光色只有这里定义过，别删"
    assert "var(--skeleton-hi)" in css, "骨架屏渐变要用 --skeleton-hi"


def test_console_inline_root_has_no_dead_blue_variables():
    """内联 :root 里的旧蓝色时代变量全是死代码（被 theme.css / companion.css 覆盖）。"""
    head = _console_inline_css().replace(" ", "").lower()
    for dead in ("--bg:#f7f8fb", "--card:#ffffff", "--accent:#4d6bfe",
                 "--blue:#4d6bfe", "--text:#202635", "--shadow:0",
                 "--topbar-bg:rgba(255,255,255,.82)"):
        assert dead not in head, f"内联 :root 还留着死变量 {dead}"


def test_console_1100px_breakpoint_lives_in_companion_css():
    """1100px 断点要搬进 companion.css，且排在基础规则之后。

    内联 <style> 先加载、companion.css 后加载，同优先级下后者赢 ——
    断点留在内联里等于从来没生效过（.stats 一直是 4 列）。
    """
    raw = _companion_css()
    assert "@media(max-width:1100px)" in raw.replace(" ", ""), \
        "1100px 断点要搬进 companion.css"
    assert "@media(max-width:1100px)" not in _console_inline_css().replace(" ", ""), \
        "失效断点不能留在内联 <style> 里"
    assert raw.index(".stats{") < raw.index("@media(max-width:1100px)"), \
        "1100px 断点必须排在 .stats 基础规则之后，否则不生效"


def test_console_1100px_breakpoint_actually_changes_layout():
    """断点搬过来不能是空壳：至少要把概览卡从 4 列改成 2 列。"""
    block = _css_block(_companion_css(), "@media(max-width:1100px)")
    assert ".stats" in block and "repeat(2" in block, \
        f"1100px 断点里要把概览卡改成 2 列：{block}"


#: Task 9 要收口的控制台 chrome 规则 → 必须换成令牌
CONSOLE_TOKEN_RULES = (
    (".answer.error", ("var(--red-bg)", "var(--red)")),
    (".hint.warn", ("var(--red-bg)", "var(--red)")),
    (".hint.ok", ("var(--green-bg)", "var(--green)")),
    (".hint.amber", ("var(--amber-bg)", "var(--amber-d)")),
    (".error-banner", ("var(--red-bg)",)),
    (".bar-row .fill", ("var(--accent-lt)", "var(--accent)", "var(--bg)")),
    (".qtag.LOW", ("var(--red-bg)", "var(--red)")),
    (".qtag.MID", ("var(--amber-bg)", "var(--amber-d)")),
    (".qtag.HIGH", ("var(--green-bg)", "var(--green)")),
    (".danger h3", ("var(--red)",)),
    ("button.btn.danger-btn", ("var(--red-bg)", "var(--red)")),
    ("::-webkit-scrollbar-thumb", ("var(--border)",)),
    ("::-webkit-scrollbar-thumb:hover", ("var(--faint)",)),
)


def test_console_chrome_colors_use_theme_tokens():
    """控制台的 chrome 色值走令牌，不再写死旧蓝色时代的十六进制。"""
    css = _console_inline_css()
    for selector, tokens in CONSOLE_TOKEN_RULES:
        rule = _css_rule(css, selector)
        assert rule, f"没找到规则 {selector}"
        assert "#" not in rule, f"{selector} 还写死了十六进制色：{rule}"
        for token in tokens:
            assert token in rule, f"{selector} 没有用 {token}：{rule}"


def test_console_dark_overrides_do_not_pin_hardcoded_colors():
    """深色下不用再「修正」写死的语义色：规则走令牌后两个主题自动适配。"""
    css = _console_inline_css()
    for selector in (".answer.error", ".error-banner",
                     "button.btn.danger-btn", ".bar-row .fill"):
        rule = _css_rule(css, ':root[data-theme="dark"] ' + selector)
        assert not rule, f"深色下还钉着写死色值：{rule}"


def test_console_css_variables_all_have_a_source():
    """页面里用到的每个 var(--x) 都要有来源：令牌表 / companion.css / 内联兜底。

    变量没有来源时浏览器会当它不存在 —— 颜色直接变透明，界面看着像坏了。
    """
    from app.core.qt.ui_theme import DARK, LIGHT

    html, css = _console_html(), _companion_css()
    tokens = set(LIGHT) | set(DARK)
    defined = set(re.findall(r"(--[a-z0-9-]+)\s*:", css))
    defined |= set(re.findall(r"(--[a-z0-9-]+)\s*:", _console_inline_css()))
    used = set(re.findall(r"var\(\s*(--[a-zA-Z0-9-]+)", html + css))
    # 自带兜底值的 var(--x, 兜底) 自己就能兜住
    with_fallback = set(re.findall(r"var\(\s*(--[a-zA-Z0-9-]+)\s*,", html + css))
    missing = sorted(v for v in used - with_fallback
                     if v.lstrip("-") not in tokens and v not in defined)
    assert not missing, f"这些 CSS 变量没有来源：{missing}"


def test_console_tinted_text_tokens_meet_contrast():
    """语义色文字压同族底色，两个主题都要 ≥ 4.5:1。

    --amber 压 --amber-bg 只有 4.46:1，正文不够，所以文字用更深的 --amber-d
    （令牌表里本来就有这一档，不用新增令牌）。
    """
    from app.core.qt.ui_theme import DARK, LIGHT

    for table in (LIGHT, DARK):
        for fg, bg in (("red", "red-bg"), ("green", "green-bg"),
                       ("amber-d", "amber-bg")):
            ratio = _contrast_ratio(table[fg], table[bg])
            assert ratio >= 4.5, (
                f"{fg} {table[fg]} 压 {bg} {table[bg]} 只有 {ratio:.2f}:1")


def test_mail_error_text_never_leaks_server_english():
    """服务端英文原文（Internal Server Error）不能直接甩给用户。

    公共 api() 抛的是「路径 + 状态码」，邮件请求失败还会带上服务端原文 ——
    原样拼进顶栏就是「邮件同步失败：Internal Server Error」，用户看不懂。
    """
    js = _mail_js()
    helper = _mail_handler(js, "function mailErrorText(", "\nfunction ")
    assert "详情见服务端日志" in helper, "拿不到可读信息时要给中文兜底"
    assert not re.search(r"return[^;]*\braw\b", helper), \
        "分支不能直接返回未经处理的 raw（那是服务端英文原文）"
    assert "\\u4e00" in helper or re.search("[\u4e00-\u9fff]", helper), \
        "要先筛出中文原文再拼给用户，英文原文要过滤掉"
    assert len(re.findall(r"return ", helper)) >= 3, \
        "三个失败分支都要有中文说法"


def test_mail_read_notice_survives_outer_failure():
    """已读没保存成功的提示不能被外层 catch 吞掉。

    外层 catch 报的是详情区错误（取信失败），已读提示走顶栏 —— 两件事都该告诉
    用户，所以提示放在 finally 里。
    """
    js = _mail_js()
    block = _mail_handler(js, "async function openMail(", "function mailboxAddress")
    finally_at = block.find("finally{")
    assert finally_at >= 0, "已读提示要放在 finally 里，外层失败时才不会被吞掉"
    assert block.find("mailNotice(readNotice)") > finally_at, \
        "已读提示要写在 finally 里"

# ---------------------------------------------------------------------------
# Task 10：焦点可见与键盘可达
# ---------------------------------------------------------------------------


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


def test_console_filters_are_real_buttons():
    """会话筛选 chip 要是真按钮（span 既不能 Tab 聚焦也不能按 Enter）。"""
    html = _console_html()
    assert '<span class="chip active" data-f="all">' not in html, "筛选 chip 要改成 button"
    assert 'aria-pressed' in html


def test_console_filter_chips_declare_aria_pressed():
    """五个筛选 chip 都要带 aria-pressed，并且由一个函数统一同步。"""
    html = _console_html()
    chips = re.findall(r"<button[^>]*class=\"chip[^\"]*\"[^>]*>", html)
    assert len(chips) == 5, f"筛选 chip 数量不对：{len(chips)}"
    for chip in chips:
        assert "aria-pressed" in chip, f"chip 缺 aria-pressed：{chip}"
    assert "function syncFilterChips" in html, "筛选 chip 的选中态要有一个统一同步函数"
    # 两处状态切换（清除筛选 / 点击 chip）都要走同一个同步函数，别各写一份
    assert html.count("syncFilterChips()") >= 2, "清除筛选与点击筛选都要同步 aria-pressed"
    # 筛选 chip 的点击处理里不能还留着「先全 remove、再给选中的加 class」的旧写法
    handler = html[html.index('$("#filters").addEventListener'):]
    handler = handler[:handler.index("\n});")]
    assert 'classList.remove("active")' not in handler, \
        "旧的逐个改 class 的写法要换成统一同步函数"
    assert 'classList.add("active")' not in handler, \
        "旧的逐个改 class 的写法要换成统一同步函数"


def test_console_search_has_aria_label():
    """搜索框要有 aria-label（只有 placeholder 时读屏软件读不出用途）。"""
    html = _console_html()
    tag = re.search(r"<input[^>]*id=\"search\"[^>]*>", html)
    assert tag, "找不到搜索框"
    assert "aria-label" in tag.group(0), f"搜索框缺 aria-label：{tag.group(0)}"


def test_inbox_button_aria_follows_unread_count():
    """收件箱按钮的 aria-label 要带未读数，没有未读时就是「打开收件箱」。"""
    html = _console_html()
    tag = re.search(r"<button[^>]*id=\"headerInboxBtn\"[^>]*>", html)
    assert tag, "顶栏收件箱按钮要有 id 才能被脚本定位"
    assert "aria-label" in tag.group(0), "收件箱按钮要有 aria-label"

    js = (CONSOLE_STATIC / "companion.js").read_text("utf-8")
    helper = js[js.index("function inboxCounts("):]
    helper = helper[: helper.index("\n}")]
    assert "headerInboxBtn" in helper, "未读数要同步到收件箱按钮上"
    assert "条未读" in helper, "aria-label 要写明还有多少条未读"


def test_chat_input_has_explicit_tab_order():
    """聊天窗输入区要按「输入框 → 附件 → 生成 → 语音 → 发送」排 Tab 顺序。"""
    src = (ROOT / "app/ui/chat_window/__init__.py").read_text("utf-8")
    assert "setTabOrder" in src, "输入区没有设 Tab 顺序"
    for widget in ("input_edit", "upload_btn", "media_btn", "mic_btn", "send_btn"):
        assert widget in src, f"Tab 顺序里少了 {widget}"
    chain = re.findall(r"setTabOrder\(self\.(\w+),\s*self\.(\w+)\)", src)
    assert ("input_edit", "upload_btn") in chain, "输入框之后不是附件按钮"
    assert ("upload_btn", "media_btn") in chain, "附件按钮之后不是生成按钮"
    assert ("media_btn", "mic_btn") in chain, "生成按钮之后不是语音按钮"
    assert ("mic_btn", "send_btn") in chain, "语音按钮之后不是发送按钮"


def test_console_drops_legacy_blue_focus_ring():
    """控制台里不能还留着旧蓝 #4d6bfe / rgba(77,107,254,...) 的焦点环与动画。"""
    for name, css in (("dashboard.html", _console_inline_css()),
                       ("companion.css", _companion_css())):
        # 注释里提一嘴旧色值不算残留，剥掉注释再查
        body = _strip_css_comments(css)
        assert "77,107,254" not in body, f"{name} 还留着旧蓝 rgba"
        for line in body.splitlines():
            if "#4d6bfe" in line:
                # 状态条语义色板是故意保留的（见下），其它地方不许再出现旧蓝
                assert ".cs-row .fill" in line, f"{name} 还有旧蓝色：{line.strip()}"


def test_console_focus_ring_meets_wcag_1411():
    """焦点环与相邻颜色的对比度要 ≥ 3:1（WCAG 1.4.11 非文本控件焦点指示）。"""
    from app.core.qt.ui_theme import DARK, LIGHT

    css = _console_inline_css()
    rule = _css_rule_by_prefix(css, "button.btn:focus-visible,.chip:focus-visible")
    assert rule, "找不到控制台焦点环规则"
    assert "var(--accent)" in rule, "焦点环要跟主题走"
    for table in (LIGHT, DARK):
        ring = table["accent"]
        for neighbour in ("surface", "card", "border", "bg"):
            ratio = _contrast_ratio(ring, table[neighbour])
            assert ratio >= 3.0, (
                f"焦点环 {ring} 压 {neighbour} {table[neighbour]} 只有 {ratio:.2f}:1")


def test_console_danger_hover_uses_token_and_meets_contrast():
    """危险小按钮的悬停态要跟主题走，两个主题都要 ≥ 4.5:1。"""
    from app.core.qt.ui_theme import DARK, LIGHT

    css = _console_inline_css()
    rule = _css_rule(css, ".set-mini.danger:hover")
    assert rule, "找不到危险小按钮的悬停规则"
    assert "var(--red)" in rule, "危险悬停态要写令牌名"
    assert "#b42318" not in rule
    for table in (LIGHT, DARK):
        ratio = _contrast_ratio(table["red"], table["red-bg"])
        assert ratio >= 4.5, (
            f"危险悬停文字 {table['red']} 压 {table['red-bg']} 只有 {ratio:.2f}:1")


def test_console_amber_tag_uses_readable_amber():
    """琥珀标签用 --amber-d：--amber 压 --amber-bg 只有 4.46:1，正文不够。"""
    from app.core.qt.ui_theme import DARK, LIGHT

    css = _console_inline_css()
    rule = _css_rule(css, ".mini-tag.est")
    assert rule, "找不到琥珀小标签规则"
    assert "var(--amber-d)" in rule, "琥珀标签要用 --amber-d"
    for table in (LIGHT, DARK):
        ratio = _contrast_ratio(table["amber-d"], table["amber-bg"])
        assert ratio >= 4.5, (
            f"琥珀标签 {table['amber-d']} 压 {table['amber-bg']} 只有 {ratio:.2f}:1")

# ---------------------------------------------------------------------------
# Task 11：桌宠气泡 / 状态栏 / 快捷输入框令牌化
# ---------------------------------------------------------------------------


def _composite_white(base: str, alpha: float) -> str:
    """白色按 alpha 压在底色上（状态栏的玻璃轨道就是这么来的）。"""
    text = base.lstrip("#")
    out = []
    for index in (0, 2, 4):
        value = int(text[index:index + 2], 16)
        out.append(round(alpha * 255 + (1 - alpha) * value))
    return "#%02X%02X%02X" % tuple(out)


def test_token_tables_drop_veil_and_keep_overlay_unique():
    """veil 跟 overlay 同值，会让 rgba 反查命中两个令牌 → 深色下不跟随主题。

    删掉 veil 之后 overlay 成为 #3A2E6E 的唯一命中，
    状态栏面板的 rgba(58,46,110,160) 才能在深色下换成近黑半透明。
    """
    from app.core.qt.ui_theme import DARK, LIGHT

    assert "veil" not in LIGHT and "veil" not in DARK, "veil 令牌要删掉"
    assert "veil-text" in LIGHT and "veil-text" in DARK, \
        "veil-text 是半透明面板上的文字色，要留着"
    light_values = [value.lower() for value in LIGHT.values()]
    assert light_values.count(LIGHT["overlay"].lower()) == 1, \
        "overlay 的色值在浅色表里必须唯一，否则 rgba 反查不换色"


def test_status_bar_panel_rgba_follows_theme_in_dark(qapp):
    """状态栏面板的 rgba 在深色下要换成近黑半透明。

    删掉同值的 veil 之后，rgba(58,46,110,160) 在浅色表里唯一命中 overlay，
    深色下才会换成 rgba(27,26,25,160)：半透明观感保留、颜色跟随主题。
    """
    from app.core.qt.ui_theme import DARK
    from app.ui.theme_manager import install_theme

    manager = install_theme("dark")
    try:
        overlay = DARK["overlay"]
        assert manager.translate("background-color: rgba(58,46,110,160);") == (
            "background-color: rgba(%d,%d,%d,160);" % (
                int(overlay[1:3], 16), int(overlay[3:5], 16), int(overlay[5:7], 16)))
    finally:
        install_theme("light")


def test_meter_tokens_exist_in_both_themes_and_do_not_overlap():
    """四条状态条颜色两个主题都要有，色值不能跟别的令牌重叠。"""
    from app.core.qt.ui_theme import DARK, LIGHT

    names = ("meter-strength", "meter-food", "meter-drink", "meter-feeling")
    for table in (LIGHT, DARK):
        counts = {}
        for value in table.values():
            counts[value.lower()] = counts.get(value.lower(), 0) + 1
        for name in names:
            assert name in table, f"缺令牌 {name}"
            assert counts[table[name].lower()] == 1, \
                f"{name} 的色值在表里不唯一（rgba 反查会失效）"
    light_values = {value.lower() for value in LIGHT.values()}
    dark_values = {value.lower() for value in DARK.values()}
    assert not (light_values & dark_values), "两张表的色值不能重叠"


def test_meter_colors_are_visible_on_the_status_bar_track():
    """四条状态色压在状态栏轨道上都要 ≥ 3:1（不然深浅两主题下都看不清）。"""
    from app.core.qt.ui_theme import DARK, LIGHT

    names = ("meter-strength", "meter-food", "meter-drink", "meter-feeling")
    for table in (LIGHT, DARK):
        track = _composite_white(table["overlay"], 26 / 255)
        for name in names:
            ratio = _contrast_ratio(table[name], track)
            assert ratio >= 3.0, f"{name} {table[name]} 压轨道 {track} 只有 {ratio:.2f}:1"


def test_pet_bubble_uses_theme_tokens():
    """桌宠气泡不能写死颜色：深色下要跟着主题变。"""
    src = (ROOT / "app/ui/pet_window.py").read_text("utf-8")
    for color in ("#28283c", "#e4dff5", "QColor(70, 60, 140, 50)"):
        assert color not in src, f"桌宠气泡还写着死色 {color}"
    for token in ("@bubble-bg", "@bubble-text", "@bubble-border"):
        assert token in src, f"气泡 QSS 缺令牌 {token}"


def test_pet_status_bar_uses_tokens():
    """状态栏文字与四条状态色都要跟主题走。"""
    src = (ROOT / "app/ui/pet_window.py").read_text("utf-8")
    assert "@veil-text" in src, "状态栏文字要跟主题走"
    for token in ("@meter-strength", "@meter-food", "@meter-drink", "@meter-feeling"):
        assert token in src, f"状态条缺令牌 {token}"


def test_status_bar_rows_show_numeric_values(pet_window):
    """状态栏每行末尾要有数值，光有色条看不出体力剩多少。"""
    from app.modules.pet.state import PetState

    pet = pet_window
    state = PetState(strength=42.0, strength_food=77.0,
                     strength_drink=13.0, feeling=58.0)
    pet.attach_state(state)
    # 状态栏是懒建的：显示的那一刻才要把当前数值刷出来
    pet.toggle_status_bar(True)

    values = getattr(pet, "_status_values", {})
    assert set(values) == {"strength", "food", "drink", "feeling"}, \
        "状态栏四行都要有数值标签"
    assert values["strength"].text() == "42"
    assert values["food"].text() == "77"
    assert values["drink"].text() == "13"
    assert values["feeling"].text() == "58"


def test_quick_chat_input_uses_tokens():
    """快捷输入框底色与字色都要跟主题走。"""
    src = (ROOT / "app/ui/pet_window.py").read_text("utf-8")
    assert "@input-bg" in src, "快捷输入框底色要跟主题走"
    assert "color: @text" in src, \
        "快捷输入框要显式写字色（深色下不能继承浅色字压半透明白底）"


def test_bubble_paint_path_falls_back_when_token_is_missing(monkeypatch, pet_window):
    """令牌取不到时要回退，不能让异常冒进 Qt 事件循环（会直接干掉窗口）。"""
    from app.core.qt import ui_theme

    def _boom(*args, **kwargs):
        raise KeyError("未知界面令牌：bubble-bg")

    monkeypatch.setattr(ui_theme, "current_token", _boom)
    pet = pet_window
    pet.show_bubble("令牌取不到也不能崩")
    assert pet._bubble_label.text() == "令牌取不到也不能崩"


def test_avatar_char_contrast_meets_readability():
    """头像圆圈里的字（@bg）压头像底色，两个主题都要 ≥ 4.5:1。"""
    from app.core.qt.ui_theme import DARK, LIGHT

    for table in (LIGHT, DARK):
        for key in ("accent", "accent-d", "blue"):
            ratio = _contrast_ratio(table["bg"], table[key])
            assert ratio >= 4.5, (
                f"{key} {table[key]} 压 @bg 只有 {ratio:.2f}:1")


def test_avatar_gradient_uses_readable_pair():
    """bot 头像渐变要用 accent → accent-d。

    原来的 accent-lt → accent 渐变，浅端 accent-lt 压 @bg 只有 2.35:1，
    圆圈里的字看不清。
    """
    src = (ROOT / "app/ui/chat_window/__init__.py").read_text("utf-8")
    assert '_theme_color("accent-lt")' not in src, \
        "头像渐变起点不能是 accent-lt（@bg 压它浅色只有 2.35:1）"
    assert '_theme_color("accent-d")' in src, "头像渐变要用 accent → accent-d"

# ---------------------------------------------------------------------------
# Task 12：托盘菜单收敛
# ---------------------------------------------------------------------------


def test_tray_menu_is_compact_and_has_advanced_submenu():
    """开发类入口要收进高级子菜单，顶层菜单项不能一长串。"""
    src = (ROOT / "app/core/qt/tray.py").read_text("utf-8")
    assert "高级" in src, "开发类入口要收进高级子菜单"
    assert src.count("menu.addAction(") <= 8, "托盘菜单项还是太多"
    for action in ("act_trace", "act_memory", "act_demo"):
        assert f"menu.addAction(self.{action})" not in src, \
            f"{action} 要收进高级子菜单，不能留在顶层"


def test_tray_advanced_submenu_holds_dev_entries(qapp):
    """高级子菜单里放会话与诊断 / 管理长期记忆 / Live2D Demo 三项。"""
    from app.core.qt.tray import TrayController

    tray = TrayController("测试托盘")
    try:
        menu = tray.tray.contextMenu()
        top = [action.text() for action in menu.actions() if action.text()]
        assert "高级" in top, f"顶层菜单没有高级子菜单：{top}"
        assert len(top) <= 8, f"顶层菜单项还是太多：{top}"
        submenu = next(action.menu() for action in menu.actions()
                       if action.text() == "高级")
        sub = [action.text() for action in submenu.actions() if action.text()]
        assert sub == ["会话与诊断", "管理长期记忆", "Live2D Demo"], sub
        for label in ("会话与诊断", "管理长期记忆", "Live2D Demo"):
            assert label not in top, f"{label} 不该留在顶层菜单"
    finally:
        tray.tray.hide()


def test_pet_window_reports_visibility_changes(qapp, pet_window):
    """桌宠显示 / 隐藏要发信号，托盘菜单才知道该灰掉哪一个。"""
    seen = []
    pet_window.visibility_changed.connect(seen.append)
    pet_window.show()
    qapp.processEvents()
    pet_window.hide()
    qapp.processEvents()
    assert seen == [True, False], f"可见性信号没发对：{seen}"


def test_tray_visibility_actions_are_mutually_exclusive(qapp, pet_window):
    """桌宠可见时只给「隐藏」，不可见时只给「显示」。"""
    from app.core.qt.qt_compat import QObject
    from app.core.qt.tray import TrayController
    from app.ui.ui_controller import UIController

    controller = UIController.__new__(UIController)
    QObject.__init__(controller)
    tray = TrayController("测试托盘")
    controller.tray = tray
    controller.pet = pet_window
    try:
        pet_window.show()
        qapp.processEvents()
        controller._refresh_tray_visibility()
        assert not tray.act_show.isEnabled(), "桌宠显示时「显示桌宠」不该可点"
        assert tray.act_hide.isEnabled(), "桌宠显示时「隐藏桌宠」该可点"

        pet_window.hide()
        qapp.processEvents()
        controller._refresh_tray_visibility()
        assert tray.act_show.isEnabled(), "桌宠隐藏时「显示桌宠」该可点"
        assert not tray.act_hide.isEnabled(), "桌宠隐藏时「隐藏桌宠」不该可点"
    finally:
        tray.tray.hide()

# ---------------------------------------------------------------------------
# Task 13：聊天用户气泡自适应宽度
# ---------------------------------------------------------------------------


def test_user_bubble_is_not_fixed_85_percent_width():
    """用户气泡不该是 85% 固定宽的整条色带（只写一个「好」字也占半屏）。"""
    src = (ROOT / "app/ui/chat_window/rendering.py").read_text("utf-8")
    assert 'width="85%"' not in src, "用户气泡不该是 85% 固定宽的整条色带"


def test_bubble_style_bot_constant_is_gone():
    """_BUBBLE_STYLE_BOT 全仓没人用，是死常量。"""
    src = (ROOT / "app/ui/chat_window/__init__.py").read_text("utf-8")
    assert "_BUBBLE_STYLE_BOT" not in src, "没人用的气泡样式常量要删掉"


def test_rendered_user_bubble_has_no_percentage_width(qapp):
    """渲染出来的用户气泡不许再带百分比宽度。"""
    from app.ui.chat_window.message import Message
    from app.ui.chat_window.rendering import MessageRendering

    class _Stub(MessageRendering):
        _BUBBLE_STYLE_USER = (
            "background:#F2E4E7;border:1px solid #E4DDD5;padding:10px 14px;"
            "color:#302E2D;font-size:11pt;line-height:1.7;")

        def _render_markdown(self, text, width=0, image_map=None):
            return "<p>%s</p>" % text

    html = _Stub()._msg_html(Message(role="user", content="好", ts=0))
    assert "<table align=\"right\"" in html, "用户气泡要靠右"
    assert not re.search(r'width="[0-9.]+%"', html), \
        f"渲染出来的气泡还带百分比宽度：{html[:200]}"


# ---------------------------------------------------------------------------
# Task 14：配色与文案收尾（本地配色副本清零 + 游戏窗去表情符号）
# ---------------------------------------------------------------------------

#: Task 14 收口的文件
TASK14_FILES = (
    "app/ui/pet_panel.py",
    "app/ui/chat_window/history_dialog.py",
    "app/ui/widgets/file_dialog.py",
    "app/ui/chat_window/__init__.py",
)

#: ui_style 顶部那批颜色常量：QSS 里写令牌名，不做常量回填
#: （按色值反查会取错令牌 —— 同一个色值可能对应语义完全不同的令牌）
UI_STYLE_COLOR_CONSTANTS = (
    "ACCENT", "ACCENT_LT", "ACCENT_DK", "ACCENT_BG", "TEXT", "TEXT_SUB",
    "CARD", "CARD_GRAD", "BORDER", "DANGER",
)

#: 这批本地写死色值要清掉（Tailwind 灰蓝 / 旧 iOS 灰 / 录音高亮粉）
TASK14_BANNED_HEX = (
    "#fbfafd", "#eceaf5", "#3d3d50", "#8a8a9c", "#a8a8b8", "#8e8e93", "#ffcccc",
)

#: 表情符号 / 装饰符号的码点区间。中文标点与 CJK 不在这些区间里，不会误伤。
EMOJI_RANGES = (
    (0x1F000, 0x1FAFF),   # 表情与象形符号
    (0x2600, 0x27BF),     # 杂项符号 + 装饰符号（✓ ✕ • ♡ ⚠ ☠ ♟）
    (0x2190, 0x21FF),     # 箭头
    (0x2B00, 0x2BFF),     # 杂项符号与箭头
    (0x2300, 0x23FF),     # 杂项技术符号（⏱ ⏳）
    (0x2460, 0x24FF),     # 带圈数字
    (0x25A0, 0x25FF),     # 几何图形
)


def _symbol_hits(text: str):
    """返回文本里出现的表情 / 装饰符号（去重、按码位排序）。"""
    return sorted({ch for ch in text
                   if any(lo <= ord(ch) <= hi for lo, hi in EMOJI_RANGES)})


def test_task14_no_ui_style_color_constant_backfill():
    """QSS 里不许再回填 ui_style 的颜色常量：按色值反查会取错令牌。"""
    for rel in TASK14_FILES:
        src = (ROOT / rel).read_text("utf-8")
        for name in UI_STYLE_COLOR_CONSTANTS:
            assert not re.search(r"\{ui_style\.%s\b" % name, src), \
                f"{rel} 里还有 {{ui_style.{name}}} 常量回填"


def test_task14_no_local_chrome_hex():
    """这批写死色值要清掉，换成令牌名。"""
    for rel in TASK14_FILES:
        src = (ROOT / rel).read_text("utf-8").lower()
        for color in TASK14_BANNED_HEX:
            assert color not in src, f"{rel} 里还留着写死色 {color}"


def test_task14_pet_panel_and_history_use_token_names():
    """桌宠面板与会话历史窗的皮肤走令牌名。"""
    panel = (ROOT / "app/ui/pet_panel.py").read_text("utf-8")
    for token in ("@sub", "@accent", "@accent-bg", "@accent-lt", "@text"):
        assert token in panel, f"桌宠面板皮肤里没有 {token}"
    history = (ROOT / "app/ui/chat_window/history_dialog.py").read_text("utf-8")
    assert "background:@card" in history.replace(" ", ""), \
        "会话历史窗的对话框底色要写令牌名"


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


def test_game_windows_have_no_emoji_or_symbols():
    """三个游戏窗里不许再出现表情符号 / 装饰符号。"""
    for name in ("gomoku_window.py", "xiangqi_window.py", "werewolf_window.py"):
        src = (ROOT / "app/ui/games" / name).read_text("utf-8")
        hits = _symbol_hits(src)
        assert not hits, f"{name} 里还有表情符号：{hits}"


def test_werewolf_roles_keep_chinese_names():
    """去掉角色表情之后，角色身份还得一眼认得出。"""
    from app.modules.games.werewolf import ROLE_LABEL

    for role in ("wolf", "seer", "witch", "hunter", "villager"):
        assert ROLE_LABEL.get(role), f"缺少角色中文名：{role}"
    src = (ROOT / "app/ui/games/werewolf_window.py").read_text("utf-8")
    assert "ROLE_EMOJI" not in src, "角色表情字典还在"
    assert "ROLE_LABEL" in src, "座位角色名要改用中文角色名"


def test_werewolf_seat_role_label_shows_chinese_role_name(qapp):
    """座位上的角色标签要显示中文角色名（不是空的，也不是表情符号）。"""
    from app.ui.games.werewolf_window import WerewolfWindow

    win = WerewolfWindow()
    win.show()
    qapp.processEvents()
    try:
        win._on_state({
            "day": 1, "self_seat": 0, "sheriff": None,
            "seats": [{"seat": i, "name": f"玩家{i}", "alive": True,
                       "role": "wolf" if i == 0 else "villager"}
                      for i in range(9)],
        })
        qapp.processEvents()
        role_txt = win._seat_role[0][1].text()
        assert "狼人" in role_txt, f"0 号座位的角色标签没有中文角色名：{role_txt!r}"
        assert not _symbol_hits(role_txt), role_txt

        win._on_your_role("seer")
        assert "预言家" in win.role_lbl.text(), win.role_lbl.text()
        assert not _symbol_hits(win.role_lbl.text()), win.role_lbl.text()
    finally:
        win.close()
        win.deleteLater()


def test_recording_button_uses_semantic_token():
    """录音高亮改用语义令牌，不再写死粉色。"""
    src = (ROOT / "app/ui/chat_window/__init__.py").read_text("utf-8")
    assert "@red" in src, "录音按钮没有走语义令牌"
    assert "background-color: #ffcccc" not in src


def test_recording_button_state_is_distinguishable():
    """录音态底色跟常态底色要差得开（≥ 3:1），按钮文字也要看得清。"""
    from app.core.qt.ui_theme import DARK, LIGHT

    for table in (LIGHT, DARK):
        ratio = _contrast_ratio(table["red"], table["card"])
        assert ratio >= 3.0, (
            f"录音态底色 {table['red']} 压常态底色 {table['card']} 只有 {ratio:.2f}:1")
        text_ratio = _contrast_ratio(table["bg"], table["red"])
        assert text_ratio >= 4.5, (
            f"录音态文字 {table['bg']} 压底色 {table['red']} 只有 {text_ratio:.2f}:1")


# ---------------------------------------------------------------------------
# Task 15：ui_style.py 的 QSS 全量令牌化
# ---------------------------------------------------------------------------

#: 令牌化之后 ui_style 不该再导出的颜色常量
UI_STYLE_DEAD_CONSTANTS = (
    "ACCENT", "ACCENT_LT", "ACCENT_DK", "ACCENT_BG", "TEXT", "TEXT_SUB",
    "CARD", "CARD_GRAD", "BORDER", "DANGER",
)

#: 深色档有 8 个色值跟浅色档撞了（两表色值集合不许重叠），
#: 各加了 1~2 个色阶：肉眼无差，但深色聊天正文不再是逐字一致。
CHAT_DARK_TWEAKED = {
    "chat-border-summary": "#4a4a5e",
    "chat-border-file-edit-block": "#b45309",
    "chat-border-file-edit-row": "#b45309",
    "chat-text-file-edit-head": "#fbbf24",
    "chat-text-terminal-head": "#94a3b8",
    "chat-text-terminal-out": "#cbd5e1",
    "chat-fg-terminal": "#e2e8f0",
    "chat-text-mark-cancel": "#9ca3af",
}

#: 令牌化之前聊天正文浅色样式表的 sha256（改名不改值 → 必须逐字不变）
CHAT_LIGHT_CSS_SHA = "e19aacf7fc4eb8a7a35b6e0f3d44d3a2f3321b5da7478919822c201af7817649"

#: 令牌化之前深色调色板（去掉那 8 个微调过的键）的 sha256
CHAT_DARK_PALETTE_SHA = "7e6c7587dc7e9b522f6c4f6470b99aaea24988c9d62c5b35a4dc98bfb2093858"

#: 用户气泡内联样式里的三个色值（chat_window/__init__.py）：
#: 切主题时靠 chat_color_map 按色值重新着色
LOWER_BUBBLE_BG = "#f2e4e7"
LOWER_BUBBLE_BORDER = "#e4ddd5"
LOWER_TEXT = "#302e2d"


def _ui_style_source() -> str:
    """ui_style.py 源码（剥掉 data-URI 图片，那不是颜色）。"""
    src = (ROOT / "app/ui/ui_style.py").read_text("utf-8")
    return re.sub(r'url\("[^"]*"\)', "url()", src)


def test_ui_style_has_no_hex_color_values():
    """ui_style.py 里不该再有 hex 色值：颜色只认令牌表。"""
    hits = re.findall(r"#[0-9a-fA-F]{6}\b", _ui_style_source())
    assert not hits, f"ui_style.py 里还留着 hex 色值：{sorted(set(hits))}"


def test_ui_style_has_no_color_constant_placeholders():
    """{ACCENT} 这种常量回填也要清掉。"""
    src = (ROOT / "app/ui/ui_style.py").read_text("utf-8")
    for name in UI_STYLE_DEAD_CONSTANTS:
        assert not re.search(r"\{%s\}" % name, src), f"还有 {{{name}}} 占位"


def test_ui_style_no_longer_exports_color_constants():
    """颜色只走令牌名，ui_style 不再导出颜色常量。"""
    from app.ui import ui_style

    for name in UI_STYLE_DEAD_CONSTANTS:
        assert not hasattr(ui_style, name), f"ui_style 还导出颜色常量 {name}"


def test_chat_bubble_css_dead_code_is_gone():
    """CHAT_BUBBLE_CSS 是死代码（全仓无引用），一个块就占 99 个 hex。"""
    src = (ROOT / "app/ui/ui_style.py").read_text("utf-8")
    assert "CHAT_BUBBLE_CSS" not in src, "死代码还没删"
    chat_src = (ROOT / "app/ui/chat_window/__init__.py").read_text("utf-8")
    assert "CHAT_BUBBLE_CSS" not in chat_src, "失效的「保留作历史兼容」注释还在"


def test_token_tables_keep_both_invariants_after_chat_palette_move():
    """聊天调色板搬进令牌表之后：两表同键、色值集合不重叠。"""
    from app.core.qt.ui_theme import DARK, LIGHT

    assert set(LIGHT) == set(DARK), LIGHT.keys() ^ DARK.keys()
    light_values = {value.lower() for value in LIGHT.values()}
    dark_values = {value.lower() for value in DARK.values()}
    overlap = sorted(light_values & dark_values)
    assert not overlap, f"两张表的色值集合重叠了：{overlap}"


def test_chat_md_palette_comes_from_token_table():
    """聊天正文调色板从令牌表取（改名不改值 → 外观零变化）。"""
    from app.core.qt.ui_theme import DARK, LIGHT
    from app.ui import ui_style

    for key, value in ui_style._CHAT_MD_LIGHT.items():
        token = "chat-" + key.replace("_", "-")
        assert token in LIGHT, f"令牌表里缺 {token}"
        assert LIGHT[token] == value, f"{token} 的浅色值变了"
    for key, value in ui_style._CHAT_MD_DARK.items():
        token = "chat-" + key.replace("_", "-")
        assert DARK[token] == value, f"{token} 的深色值变了"


def test_chat_md_light_css_is_byte_identical():
    """聊天正文浅色样式表必须逐字不变（改名不改值 → 外观零变化）。"""
    import hashlib

    from app.ui import ui_style

    digest = hashlib.sha256(ui_style.chat_md_css("light").encode()).hexdigest()
    assert digest == CHAT_LIGHT_CSS_SHA, "浅色聊天正文样式表变了"


def test_chat_md_dark_palette_only_tweaks_eight_colors():
    """深色调色板只有那 8 个撞色的值动过，且只差 1~2 个色阶。"""
    import hashlib

    from app.core.qt.ui_theme import DARK
    from app.ui import ui_style

    palette = ui_style._CHAT_MD_DARK
    body = "\n".join("%s=%s" % (key, palette[key])
                      for key in sorted(palette)
                      if "chat-" + key.replace("_", "-") not in CHAT_DARK_TWEAKED)
    assert hashlib.sha256(body.encode()).hexdigest() == CHAT_DARK_PALETTE_SHA, \
        "深色调色板除了那 8 个值之外还有别的变了"

    for token, old in CHAT_DARK_TWEAKED.items():
        new = DARK[token]
        for part in range(3):
            assert abs(int(old[1 + part * 2:3 + part * 2], 16)
                       - int(new[1 + part * 2:3 + part * 2], 16)) <= 2, \
                f"{token} 的深色值改得太多了：{old} → {new}"


def test_chat_md_keeps_dollar_token_mechanism():
    """$token + safe_substitute 机制保留（@token 是 CSS 变量语法，QSS 不认）。"""
    from app.ui import ui_style

    template = ui_style._CHAT_MD_TEMPLATE.template
    assert "$bg_page" in template
    assert "@bg_page" not in template


def test_chat_color_map_still_maps_bubble_colors():
    """chat_color_map 还要能把已排版消息重新着色。"""
    from app.core.qt.ui_theme import DARK, LIGHT
    from app.ui import ui_style

    mapping = ui_style.chat_color_map("light", "dark")
    assert mapping[LOWER_BUBBLE_BG].lower() == DARK["accent-bg"].lower()
    assert mapping[LOWER_BUBBLE_BORDER].lower() == DARK["card-border"].lower()
    assert mapping[LOWER_TEXT].lower() == DARK["text"].lower()
    reverse = ui_style.chat_color_map("dark", "light")
    assert reverse[DARK["accent-bg"].lower()].lower() == LIGHT["accent-bg"].lower()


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


def test_ui_modules_still_import():
    """删掉颜色常量之后，各个窗口模块还得能 import。

    常量回填的漏网之鱼（有人 from app.ui.ui_style import ACCENT）只有 import 时才炸，
    这条用例把它挡在测试里，不用等到人工验收才发现。
    """
    import importlib

    for name in ("app.ui.alarm_window", "app.ui.pet_panel", "app.ui.memory_panel",
                 "app.ui.ui_style", "app.ui.theme_manager",
                 "app.ui.live2d_scene_dialog", "app.ui.widgets.dialog_shell",
                 "app.ui.widgets.file_dialog", "app.ui.chat_window.history_dialog"):
        importlib.import_module(name)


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







