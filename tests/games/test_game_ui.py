"""游戏界面回归。"""

import re
from pathlib import Path


from tests.support.colors import _contrast_ratio


ROOT = Path(__file__).resolve().parents[2]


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
        """原生字体超出预算时，可滚动到完整操作区，仍然能点击。"""
        scroll = win.layout().itemAt(0).widget()
        scroll.ensureWidgetVisible(wid, 0, 0)
        qapp.processEvents()
        viewport = scroll.viewport()
        return (wid.mapTo(viewport, wid.rect().topLeft()).y() >= 0
                and wid.mapTo(viewport, wid.rect().bottomLeft()).y() < viewport.height())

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


def test_game_window_buttons_use_theme_tokens(qapp):
    """三个游戏窗口的主按钮 / 危险按钮走令牌，不再用旧紫渐变。"""
    from app.ui.games.gomoku_window import _GOMOKU_QSS
    from app.ui.games.xiangqi_window import _XQ_QSS
    from app.ui.games.werewolf_window import _WW_QSS

    for qss in (_GOMOKU_QSS, _XQ_QSS, _WW_QSS):
        assert "qlineargradient" not in qss, "主按钮还在用旧紫渐变"
        assert "@accent" in qss, "主按钮没有走 @accent"
        assert "@danger" in qss, "危险按钮没有走 @danger"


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
