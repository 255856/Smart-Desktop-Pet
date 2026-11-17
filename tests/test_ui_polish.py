"""界面美化与体验收口的回归（令牌表、深色映射、各窗口收口）。"""

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

# 本轮补齐的 13 个新令牌
NEW_TOKENS = (
    "input-bg", "input-focus-bg", "field-border",
    "dialog-surface", "dialog-text", "dialog-sub",
    "bubble-bg", "bubble-text", "bubble-border",
    "overlay", "veil", "veil-text", "meter-track",
)

# 桌宠气泡与状态栏里既有的 rgba（app/ui/pet_window.py）：
# 这些色值在 LIGHT 里不是唯一令牌，深色下必须逐字不变，
# 否则气泡会变成深底深字。
EXISTING_RGBA = (
    "background-color: rgba(255,255,255,242);",
    "background-color: rgba(58,46,110,160);",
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
    """这几个 chrome 色值在深色主题下不跟随，导致浅底浅字。

    注意：记忆分类色（#a5f3fc 等）与狼人杀角色色是有意的语义色板，
    不属于 chrome，不在本次收口范围内。
    """
    banned = ("#fefeff", "#fbfbff", "#4a4a5e", "#9a97a8", "#f5f5fa", "#e8e8f0")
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
        assert xiangqi.history_lbl.height() == 417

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
