"""chat_window 窗口装饰辅助类。"""
from __future__ import annotations

from typing import TYPE_CHECKING

from app.core.qt.qt_compat import (
    QApplication, QCursor, QEvent, QObject, QToolTip,
)
from app.core.qt.ui_theme import current_token
from app.ui.widgets.window_drag import TitleBarDrag

if TYPE_CHECKING:
    from app.ui.chat_window import ChatWindow


# 标题栏拖动已抽到 app.ui.widgets.window_drag 供弹窗外壳共用，这里保留旧名
_TitleBarDrag = TitleBarDrag


class _AvatarHoverHook(QObject):
    """鼠标悬浮头像时弹 tooltip 显示桌宠状态（迷你进度条版）。

    之前是 stats_summary() 一行文字（"Lv.3 体力 80 饱食 60 ..."），密度低；
    现在每条状态都配一条迷你进度条（10 格 unicode 块字符），一眼能扫完。

    QToolTip 默认按 Qt::AutoText 渲染 HTML, 所以 <font color=...> 和
    <b>/<small> 都直接生效 —— 不用 QTextDocument。

    不吞事件 (返回 False) —— 让 _TitleBarDrag 仍然能拖动标题栏。
    """

    # 调色板: 令牌名 —— 生成 tooltip 的 HTML 时按当前主题解析成实色
    _BAR_FULL = "accent"      # 进度条已填的格子
    _BAR_EMPTY = "border"     # 进度条空的格子
    _LABEL = "text"           # 主标签
    _DIM = "sub"              # 次要信息（数值、状态）
    _GOOD = "green"           # 心情好
    _WARN = "amber"           # 心情低落

    def __init__(self, chat_window: "ChatWindow"):
        super().__init__(chat_window)
        self._cw = chat_window

    def eventFilter(self, obj, ev) -> bool:
        t = ev.type()
        if t == QEvent.Type.Enter:
            text = self._build_tip()
            if text:
                QToolTip.showText(QCursor.pos(), text, obj)
        elif t == QEvent.Type.Leave:
            QToolTip.hideText()
        return False

    def _build_tip(self) -> str:
        state = self._get_state()
        if state is None:
            return ""
        try:
            q = state.quantize()
        except Exception:  # noqa: BLE001
            q = {}
        app = QApplication.instance()
        bar_full = current_token(self._BAR_FULL, app)
        bar_empty = current_token(self._BAR_EMPTY, app)
        label = current_token(self._LABEL, app)
        dim = current_token(self._DIM, app)
        good = current_token(self._GOOD, app)
        warn = current_token(self._WARN, app)
        mood = q.get("mood", "MID")
        mood_text = {"LOW": "低落", "MID": "一般", "HIGH": "开心"}.get(mood, "一般")
        mood_color = {"LOW": warn, "MID": dim, "HIGH": good}.get(mood, dim)
        name = self._get_name()
        try:
            lv = state.cal_level()
            money = int(state.money)
        except Exception:  # noqa: BLE001
            lv = 0
            money = 0

        # 迷你进度条: 10 格, ■ 已填 / □ 空。颜色按当前值着色 (低值偏红/警示色)
        def bar(pct: float, color: str = "") -> str:
            pct = max(0.0, min(100.0, float(pct)))
            n = 10
            filled = int(round(pct / 100.0 * n))
            full = "■" * filled
            empty = "□" * (n - filled)
            # 已填部分用 accent 色, 空用 border 色
            full_color = color or bar_full
            return (
                f"<font color='{full_color}'>{full}</font>"
                f"<font color='{bar_empty}'>{empty}</font>")

        try:
            liking_max = int(state.likability_max)
            liking = int(state.likability)
        except Exception:  # noqa: BLE001
            liking_max = 100
            liking = 0

        # 用 <br> 换行; <small> 给副标题/副信息小字号
        rows = [
            f"<b style='color:{label}'>{name}</b>"
            f"  <span style='color:{label}'>Lv.{lv}</span>"
            f"  <span style='color:{label}'>金币 {money}</span>",
            f"<small style='color:{mood_color}'>心情 {mood_text}</small>",
            f"体力 {bar(state.strength)} "
            f"<small style='color:{dim}'>{int(state.strength)}/100</small>",
            f"饱食 {bar(state.strength_food)} "
            f"<small style='color:{dim}'>{int(state.strength_food)}/100</small>",
            f"饮水 {bar(state.strength_drink)} "
            f"<small style='color:{dim}'>{int(state.strength_drink)}/100</small>",
            f"健康 {bar(state.health)} "
            f"<small style='color:{dim}'>{int(state.health)}/100</small>",
            f"好感 {bar(liking / max(1, liking_max) * 100)} "
            f"<small style='color:{dim}'>{liking}/{liking_max}</small>",
        ]
        return "<br>".join(rows)

    def _get_state(self):
        try:
            sp = getattr(self._cw, "_state_provider", None)
            if not callable(sp):
                return None
            return sp()
        except Exception:  # noqa: BLE001
            return None

    def _get_name(self) -> str:
        try:
            char_cfg = getattr(self._cw, "char_cfg", None)
            if char_cfg is not None and getattr(char_cfg, "name", ""):
                return char_cfg.name
        except Exception:  # noqa: BLE001
            pass
        return "桌宠"


__all__ = ["_TitleBarDrag", "_AvatarHoverHook"]