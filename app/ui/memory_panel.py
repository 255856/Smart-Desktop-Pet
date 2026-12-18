# -*- coding: utf-8 -*-
"""长期记忆管理面板，支持搜索、筛选、增删、编辑和撤销。"""
from __future__ import annotations

import logging
import time
from typing import Optional

from app.core.qt.qt_compat import (
    QComboBox, QFrame, QGraphicsDropShadowEffect, QHBoxLayout, QLabel, QLineEdit,
    QColor, QObject, QEvent, QPushButton, QScrollArea, QSizePolicy, Qt,
    QToolButton, QVBoxLayout, QWidget, QDialog, Signal,
)
from app.ui import ui_style

log = logging.getLogger(__name__)

# 记忆类别 id -> 中文标签
CATEGORY_LABELS = {
    "preference": "偏好",
    "fact": "事实",
    "event": "事件",
    "skill": "技能",
    "person": "人物",
    "shared": "共同经历",
    "other": "其他",
}
# 类别小标签配色（文字 / 底色 / 边框）
# 有意的语义色板：用来区分「偏好 / 事实 / 事件 / 技能…」这些对象，
# 不属于界面 chrome，不跟主题走（深色下仍是浅底标签，属于刻意保留）。
CATEGORY_COLORS = {
    "preference": ("#be185d", "#fce7f3", "#fbcfe8"),
    "fact":       ("#1d4ed8", "#dbeafe", "#bfdbfe"),
    "event":      ("#b45309", "#fef3c7", "#fde68a"),
    "skill":      ("#047857", "#d1fae5", "#a7f3d0"),
    "person":     ("#6d28d9", "#ede9fe", "#ddd6fe"),
    "shared":     ("#0e7490", "#cffafe", "#a5f3fc"),
    "other":      ("#475569", "#f1f5f9", "#e2e8f0"),
}

# 重要性档位：显示名 -> 数值
IMPORTANCE_LEVELS = (
    ("低 ★", 0.3),
    ("中 ★★", 0.5),
    ("高 ★★★", 0.8),
)

# 界面 chrome 一律写令牌名（@token），由主题按当前配色解析，两个主题都跟得住。
#
# 有意保留的语义色板（不属于 chrome，不跟主题走）：
#   · 类别小标签色（见 CATEGORY_COLORS）与星级金色 #f5b642 —— 区分对象用；
#   · 渐变按钮与 add_card 的渐变色（旧配色残留）—— 留给配色收口任务统一换。
_MEMORY_QSS = f"""
QWidget {{
    font-family: {ui_style.FONT};
    font-size: 10pt;
    color: @text;
}}
QWidget#memory_root {{ background: transparent; }}
QLineEdit {{
    background: @input-bg;
    border: 1.5px solid @field-border;
    border-radius: 10px;
    padding: 7px 12px;
    font-size: 10pt;
    selection-background-color: @accent-bg;
}}
QLineEdit:focus {{ border-color: @accent-lt; background: @input-focus-bg; }}
QComboBox {{
    background: @input-bg;
    border: 1.5px solid @field-border;
    border-radius: 10px;
    padding: 6px 10px;
    font-size: 9pt;
    color: @text;
}}
QComboBox:hover {{ border-color: @accent-lt; }}
QComboBox QAbstractItemView {{
    background: @input-bg; border: 1px solid @field-border;
    selection-background-color: @accent-bg;
    selection-color: @accent-d;
    outline: none;
}}
QPushButton {{
    background: @input-bg;
    border: 1.5px solid @field-border;
    border-radius: 10px;
    padding: 7px 16px;
    font-weight: 600;
    font-size: 9pt;
}}
QPushButton:hover {{ border-color: @accent-lt; color: @accent-d; background: @accent-bg; }}
QPushButton#add_btn {{
    background: @accent;
    color: @bg; border: none; padding: 7px 22px; border-radius: 10px;
}}
QPushButton#add_btn:hover {{ background: @accent-d; }}
QPushButton#edit_btn {{ padding: 4px 6px; border-radius: 6px; }}
QPushButton#del_btn {{
    background: transparent; border: none; color: @faint;
    font-size: 13pt; font-weight: 700; padding: 2px 8px;
}}
QPushButton#del_btn:hover {{ color: @danger; background: @red-bg; border-radius: 8px; }}
QScrollArea#mem_scroll {{ background: transparent; border: none; }}
QWidget#mem_list_host {{ background: transparent; }}
QFrame#mem_row {{
    background: @input-bg;
    border: 1.5px solid @field-border;
    border-radius: 14px;
    padding: 1.5px;
}}
QFrame#mem_row:hover {{ border-color: @accent-lt; background: @surface-hover; }}
QFrame#add_card {{
    background: @accent-bg;
    border: 1.5px dashed @accent-lt;
    border-radius: 14px;
}}
QScrollBar:vertical {{ background: transparent; width: 6px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: @border; border-radius: 3px; min-height: 30px; }}
QScrollBar::handle:vertical:hover {{ background: @accent-lt; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
"""


def _relative_time(ts: float) -> str:
    """时间戳 → 简短相对时间。"""
    days = int((time.time() - ts) // 86400)
    if days <= 0:
        return "今天"
    if days == 1:
        return "昨天"
    if days < 7:
        return f"{days}天前"
    if days < 30:
        return f"{days // 7}周前"
    if days < 365:
        return f"{days // 30}月前"
    return f"{days // 365}年前"


class _DragFilter(QObject):
    """按住标题栏拖动整个无边框对话框。"""

    def __init__(self, win: "MemoryDialog"):
        super().__init__(win)
        self._win = win
        self._drag_pos = None

    def eventFilter(self, obj, evt):
        if evt.type() == QEvent.Type.MouseButtonPress:
            self._drag_pos = evt.globalPosition().toPoint() - self._win.frameGeometry().topLeft() \
                if hasattr(evt, "globalPosition") else evt.globalPos() - self._win.pos()
        elif evt.type() == QEvent.Type.MouseMove and self._drag_pos is not None:
            if hasattr(evt, "globalPosition"):
                self._win.move(evt.globalPosition().toPoint() - self._drag_pos)
            else:
                self._win.move(evt.globalPos() - self._drag_pos)
        elif evt.type() == QEvent.Type.MouseButtonRelease:
            self._drag_pos = None
        return False


class MemoryDialog(QDialog):
    """长期记忆管理面板（非模态，可边聊边开）。"""

    changed = Signal()   # 新增 / 删除后发出

    def __init__(self, memory, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.memory = memory
        self.setObjectName("memory_root")
        self.setWindowTitle("长期记忆")
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Dialog)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setStyleSheet(_MEMORY_QSS)
        self.resize(480, 620)
        # 最小尺寸防止拖角缩到内容不可见：
        # 宽度 420 (下面有 setMinimumWidth) + 高度 380 (单条记忆卡片 80 + 顶部工具栏 100 + 余量)
        self.setMinimumWidth(420)
        self.setMinimumHeight(380)
        # 无边框窗口补上 8 方向边缘缩放（记忆多了能拖行也能看）
        # 半透明窗口需要 freeze_translucent=False —— 否则缩放期间整块变黑
        from app.ui.widgets.frameless import FramelessResizer
        self._resizer = FramelessResizer(self, freeze_translucent=False).attach()
        self._build_ui()
        self.refresh()

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 14)
        root.setSpacing(0)

        card = QFrame(self)
        card.setObjectName("window_card")
        card.setStyleSheet(ui_style.WINDOW_CARD_QSS)
        shadow = QGraphicsDropShadowEffect(card)
        # 4 个窗统一阴影 token (跟 chat / settings 一致)
        shadow.setBlurRadius(ui_style.WINDOW_SHADOW_BLUR)
        shadow.setOffset(0, ui_style.WINDOW_SHADOW_OFFSET)
        shadow.setColor(QColor(
            ui_style.WINDOW_SHADOW_COLOR_R,
            ui_style.WINDOW_SHADOW_COLOR_G,
            ui_style.WINDOW_SHADOW_COLOR_B,
            ui_style.WINDOW_SHADOW_ALPHA))
        card.setGraphicsEffect(shadow)
        cl = QVBoxLayout(card)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(0)
        root.addWidget(card)

        header = QFrame(card)
        header.setObjectName("titlebar")
        header.setStyleSheet(ui_style.TITLEBAR_QSS)
        hl = QHBoxLayout(header)
        hl.setContentsMargins(16, 10, 10, 10)
        hl.setSpacing(8)
        title_box = QVBoxLayout()
        title_box.setSpacing(1)
        t = QLabel("长期记忆")
        t.setObjectName("titlebar_title")
        self.count_label = QLabel("")
        self.count_label.setObjectName("titlebar_subtitle")
        title_box.addWidget(t)
        title_box.addWidget(self.count_label)
        hl.addLayout(title_box)
        hl.addStretch(1)
        btn_close = QToolButton()
        btn_close.setObjectName("win_btn_close")
        btn_close.setText("×")
        btn_close.setToolTip("关闭")
        btn_close.clicked.connect(self.close)
        hl.addWidget(btn_close)
        cl.addWidget(header)
        self._drag = _DragFilter(self)
        header.installEventFilter(self._drag)

        body = QVBoxLayout()
        body.setContentsMargins(14, 12, 14, 12)
        body.setSpacing(10)
        cl.addLayout(body, 1)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("搜索记忆内容…")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self.refresh)
        row.addWidget(self.search_edit, 1)
        self.cat_combo = QComboBox()
        self.cat_combo.addItem("全部类别", "")
        for cid, label in CATEGORY_LABELS.items():
            self.cat_combo.addItem(label, cid)
        self.cat_combo.currentIndexChanged.connect(self.refresh)
        self.cat_combo.setFixedWidth(96)
        row.addWidget(self.cat_combo)
        body.addLayout(row)

        self.scroll = QScrollArea()
        self.scroll.setObjectName("mem_scroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list_host = QWidget()
        self.list_host.setObjectName("mem_list_host")
        self.list_layout = QVBoxLayout(self.list_host)
        self.list_layout.setContentsMargins(2, 2, 6, 2)
        self.list_layout.setSpacing(8)
        self.list_layout.addStretch(1)
        self.scroll.setWidget(self.list_host)
        body.addWidget(self.scroll, 1)

        self.empty_label = QLabel("还没有记住任何事，在下面添加一条吧～")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.setStyleSheet("color: @sub; font-size: 10pt; padding: 20px;")
        self.empty_label.hide()
        body.addWidget(self.empty_label)

        add_card = QFrame()
        add_card.setObjectName("add_card")
        av = QVBoxLayout(add_card)
        av.setContentsMargins(12, 10, 12, 12)
        av.setSpacing(8)
        self.new_edit = QLineEdit()
        self.new_edit.setPlaceholderText("记一条，例如：主人不喜欢吃香菜")
        self.new_edit.returnPressed.connect(self._on_add)
        av.addWidget(self.new_edit)
        row2 = QHBoxLayout()
        row2.setSpacing(8)
        self.new_cat = QComboBox()
        for cid, label in CATEGORY_LABELS.items():
            self.new_cat.addItem(label, cid)
        self.new_cat.setCurrentIndex(1)  # 默认「事实」
        self.new_cat.setFixedWidth(96)
        row2.addWidget(self.new_cat)
        self.new_imp = QComboBox()
        for label, val in IMPORTANCE_LEVELS:
            self.new_imp.addItem(label, val)
        self.new_imp.setCurrentIndex(1)  # 默认「中」
        self.new_imp.setFixedWidth(96)
        row2.addWidget(self.new_imp)
        row2.addStretch(1)
        self._editing = None
        self.cancel_edit = QPushButton("取消")
        self.cancel_edit.clicked.connect(self._end_edit)
        row2.addWidget(self.cancel_edit)
        self.cancel_edit.hide()
        btn_add = self.add_button = QPushButton("添加")
        btn_add.setObjectName("add_btn")
        btn_add.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_add.clicked.connect(self._on_add)
        row2.addWidget(btn_add)
        av.addLayout(row2)
        body.addWidget(add_card)
        self.change_feedback = QLabel("")
        self.change_feedback.setTextFormat(Qt.TextFormat.PlainText)
        self.change_feedback.setWordWrap(True)
        body.addWidget(self.change_feedback)
        self.undo_delete = QPushButton("恢复刚删除的记忆")
        self.undo_delete.hide()
        self.undo_delete.clicked.connect(self._on_restore_deleted)
        body.addWidget(self.undo_delete)
        self.undo_edit = QPushButton("撤销上次编辑")
        self.undo_edit.hide()
        self.undo_edit.clicked.connect(self._undo_edit)
        body.addWidget(self.undo_edit)

    # -------------------------------------------------------------- 数据
    def _filtered_items(self):
        """UI 层子串过滤 + 类别筛选，按时间倒序。"""
        kw = self.search_edit.text().strip().lower()
        cat = self.cat_combo.currentData()
        items = self.memory.all()
        if cat:
            items = [i for i in items if i.category == cat]
        if kw:
            items = [i for i in items if kw in i.content.lower()]
        items.sort(key=lambda i: i.created_at, reverse=True)
        return items

    def refresh(self) -> None:
        """重建列表。"""
        # 清掉旧行，保留末尾 stretch
        while self.list_layout.count() > 1:
            it = self.list_layout.takeAt(0)
            w = it.widget()
            if w is not None:
                w.deleteLater()
        items = self._filtered_items()
        total = self.memory.count()
        self.count_label.setText(f"共 {total} 条" + (f" · 筛选出 {len(items)} 条"
                                                      if self.search_edit.text().strip() or
                                                      self.cat_combo.currentData() else ""))
        self.empty_label.setVisible(len(items) == 0)
        self.scroll.setVisible(len(items) > 0)
        for it in items:
            self.list_layout.insertWidget(self.list_layout.count() - 1,
                                          self._make_row(it))

    def _make_row(self, item) -> QFrame:
        """单行记忆：类别标签 + 内容 + 星级 + 时间 + 删除。"""
        row = QFrame()
        row.setObjectName("mem_row")
        h = QHBoxLayout(row)
        h.setContentsMargins(12, 9, 8, 9)
        h.setSpacing(9)

        cid = item.category if item.category in CATEGORY_LABELS else "other"
        fg, bg, border = CATEGORY_COLORS[cid]
        cat_tag = QLabel(CATEGORY_LABELS[cid])
        cat_tag.setFixedWidth(34)
        cat_tag.setAlignment(Qt.AlignmentFlag.AlignCenter)
        cat_tag.setStyleSheet(
            f"background:{bg}; color:{fg}; border:1px solid {border};"
            "border-radius:8px; padding:2px 0; font-size:8pt; font-weight:700;")
        h.addWidget(cat_tag)

        content = QLabel(item.content)
        content.setTextFormat(Qt.TextFormat.PlainText)
        content.setWordWrap(True)
        content.setStyleSheet("color:@text; font-size:10pt; border:none; background:transparent;")
        content.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        h.addWidget(content, 1)

        stars = QLabel("★" * max(1, round(item.importance * 5)))
        # 星级金色是有意的语义色板（区分重要程度用），不跟主题走
        stars.setStyleSheet("color:#f5b642; font-size:9pt; border:none; background:transparent;")
        stars.setFixedWidth(54)
        stars.setAlignment(Qt.AlignmentFlag.AlignCenter)
        h.addWidget(stars)

        time_lbl = QLabel(_relative_time(item.created_at))
        time_lbl.setStyleSheet("color:@sub; font-size:8pt; border:none; background:transparent;")
        source = {"chat": "对话", "panel": "手动添加"}.get(getattr(item, "source", ""), "来源未记录")
        stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(item.created_at)) if item.created_at else "时间未知"
        time_lbl.setToolTip(f"{source} · {stamp}")
        content.setToolTip(f"{source} · {stamp}")
        time_lbl.setFixedWidth(44)
        time_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        h.addWidget(time_lbl)

        edit = QPushButton("编辑")
        edit.setObjectName("edit_btn")
        edit.setCursor(Qt.CursorShape.PointingHandCursor)
        edit.setMinimumWidth(46)
        edit.clicked.connect(lambda _=False: self._begin_edit(item))
        h.addWidget(edit)
        del_btn = QPushButton("×")
        del_btn.setObjectName("del_btn")
        del_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        del_btn.setToolTip("删除这条记忆")
        del_btn.clicked.connect(lambda _=False, mid=item.id: self._on_delete(mid))
        h.addWidget(del_btn)
        return row

    # -------------------------------------------------------------- 操作
    def _begin_edit(self, item):
        if not self._editing:
            self._previous_draft = self.new_edit.text()
        self._editing = item
        self.new_edit.setText(item.content)
        self.new_edit.setFocus()
        self.add_button.setText("保存")
        self.cancel_edit.show()
        self.new_cat.hide()
        self.new_imp.hide()

    def _end_edit(self):
        self._editing = None
        self.new_edit.setText(self._previous_draft)
        self.add_button.setText("添加")
        self.cancel_edit.hide()
        self.new_cat.show()
        self.new_imp.show()

    def _undo_edit(self):
        if not self.memory.edit_text(*self._undo_args):
            self.change_feedback.setText("无法撤销，请刷新后核对这条记忆。")
            return
        self.undo_edit.hide()
        self.change_feedback.setText("已撤销编辑。")
        self.refresh()
        self.changed.emit()

    def _on_add(self) -> None:
        text = self.new_edit.text().strip()
        if not text:
            return
        if len(text) > 500:
            self.change_feedback.setText("一条记忆最多 500 字。")
            return
        from app.agents.memory.privacy import sensitive_memory
        from app.core.qt.qt_compat import QMessageBox
        if sensitive_memory(text):
            if QMessageBox.question(self, "确认保存", "这段内容可能包含个人信息，仍要长期保存吗？",
                                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                return
        item = self._editing
        if item:
            if not self.memory.edit_text(item.id, item.content, text):
                self.change_feedback.setText("保存失败，记忆可能已经改变或服务未更新。请刷新后重试。")
                return
            self._undo_args = (item.id, text, item.content)
            self.undo_edit.show()
            self._end_edit()
            self.change_feedback.setText("已更新这条记忆。")
            self.refresh()
            self.changed.emit()
            return
        cat = self.new_cat.currentData() or "fact"
        imp = float(self.new_imp.currentData() or 0.5)
        added = self.memory.add(text, category=cat, importance=imp, source="panel")
        if not added:
            self.change_feedback.setText("写入失败：" + str(getattr(self.memory, "last_error", "") or "服务没有确认写入"))
            return
        self.change_feedback.setText("已记住：" + text)
        self.new_edit.clear()
        self.refresh()
        self.changed.emit()

    def _on_delete(self, mid: str) -> None:
        removed = self.memory.remove(mid)
        if not removed:
            self.change_feedback.setText("删除失败：" + str(getattr(self.memory, "last_error", "") or "记忆不存在"))
            return
        if self._editing and self._editing.id == mid:
            self._end_edit()
        self._delete_recovery = getattr(self.memory, "last_delete_recovery", "")
        self.change_feedback.setText(f"已删除 {removed} 条记忆。" +
                                    ("恢复副本已保留。" if self._delete_recovery else "当前服务未提供恢复入口。"))
        self.undo_delete.setVisible(bool(self._delete_recovery))
        self.refresh()
        self.changed.emit()

    def _on_restore_deleted(self):
        restored = self.memory.restore_deleted(self._delete_recovery)
        if not restored:
            self.change_feedback.setText("恢复失败：" + str(self.memory.last_error))
            return
        self.change_feedback.setText(f"已恢复 {restored} 条记忆。")
        self.undo_delete.hide()
        self.refresh()
        self.changed.emit()
