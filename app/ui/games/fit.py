# -*- coding: utf-8 -*-
"""小游戏窗口按屏幕可用高度自适应。

三个游戏原来把窗口高度写死（狼人杀 920、五子棋 720），在 1366×768 @125%
这类小屏上，底部按钮直接被挤出屏幕看不见。
"""
from __future__ import annotations


def fit_cell(available_height: int, chrome: int, cell_max: int = 28, cell_min: int = 20) -> int:
    """按可用高度算棋盘格子像素，夹在 [cell_min, cell_max]。"""
    room = int(available_height) - int(chrome)
    cell = room // 15 if room > 0 else cell_min
    return max(cell_min, min(cell_max, cell))


def fit_window_height(available_height: int, preferred: int, minimum: int = 240) -> int:
    """窗口高度不超过可用高度，也不低于 minimum。"""
    return max(minimum, min(int(preferred), int(available_height)))


def available_height(default: int = 900) -> int:
    """当前屏幕的可用高度（已去掉任务栏）。

    取不到屏幕信息时按 default 兜底 —— 宁可算大一点，也不要算成 0。
    """
    from app.core.qt.qt_compat import QApplication

    screen = QApplication.primaryScreen()
    return screen.availableGeometry().height() if screen else default
