# -*- coding: utf-8 -*-
"""桌宠内置小游戏（纯逻辑在各模块，UI 在 app/ui 下）。"""
from .gomoku import (
    BLACK as GOMOKU_BLACK, WHITE, SIZE, DIFFICULTIES as GOMOKU_DIFFICULTIES,
    GomokuGame, GomokuAI, evaluate_point, analyze_move,
)
from .werewolf import (
    WerewolfGame, WOLF, SEER, WITCH, HUNTER, VILLAGER,
    CAMP_WOLF, CAMP_GOOD, ROLESET_9, ROLE_LABEL,
)
from .xiangqi import (
    XiangqiGame, XiangqiAI, Move,
    RED, BLACK, EMPTY, COLS, ROWS,
    DIFFICULTIES, DIFF_DEPTH, name_of,
)

__all__ = [
    "BLACK", "WHITE", "EMPTY", "SIZE", "DIFFICULTIES",
    "GOMOKU_BLACK", "GOMOKU_DIFFICULTIES",
    "GomokuGame", "GomokuAI", "evaluate_point", "analyze_move",
    # 狼人杀（纯逻辑；多 Agent / 窗口在 app.modules.games.werewolf_director、app.ui.games.werewolf_window）
    "WerewolfGame", "WOLF", "SEER", "WITCH", "HUNTER", "VILLAGER",
    "CAMP_WOLF", "CAMP_GOOD", "ROLESET_9", "ROLE_LABEL",
    # 中国象棋（纯逻辑；UI 在 app.ui.games.xiangqi_window）
    "XiangqiGame", "XiangqiAI", "Move",
    "RED", "COLS", "ROWS", "DIFF_DEPTH", "name_of",
]
