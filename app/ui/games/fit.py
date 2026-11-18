# -*- coding: utf-8 -*-
"""小游戏窗口按屏幕可用高度自适应。

三个游戏原来把窗口高度写死（狼人杀 920、五子棋 720），在 1366×768 @125%
这类小屏上，底部按钮直接被挤出屏幕看不见。
"""
from __future__ import annotations


def fit_cell(available_height: int, chrome: int, cell_max: int = 28, cell_min: int = 20,
             *, spans: int = 15) -> int:
    """按可用高度算棋盘格子像素，夹在 [cell_min, cell_max]。"""
    room = int(available_height) - int(chrome)
    cell = room // max(1, int(spans)) if room > 0 else cell_min
    return max(cell_min, min(cell_max, cell))


def fit_window_height(available_height: int, preferred: int, minimum: int = 240) -> int:
    """优先满足可用高度；屏幕够高时保留 minimum 下限。"""
    return min(max(1, int(available_height)), max(minimum, int(preferred)))


def add_game_card(layout, card) -> None:
    """原生字体/DPI 使内容超过预算时允许滚动，避免布局反向撑大窗口。"""
    from app.core.qt.qt_compat import QFrame, QScrollArea, Qt
    from app.ui.ui_style import SCROLLBAR_QSS

    scroll = QScrollArea()
    scroll.setFrameShape(QFrame.NoFrame)
    scroll.setWidgetResizable(True)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }"
                        + SCROLLBAR_QSS)
    scroll.viewport().setAutoFillBackground(False)
    scroll.setWidget(card)
    layout.addWidget(scroll)


def available_height(default: int = 900) -> int:
    """当前屏幕的可用高度（已去掉任务栏）。

    取不到屏幕信息时按 default 兜底 —— 宁可算大一点，也不要算成 0。
    """
    from app.core.qt.qt_compat import QApplication

    screen = QApplication.primaryScreen()
    return screen.availableGeometry().height() if screen else default
