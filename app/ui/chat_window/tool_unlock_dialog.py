"""工具能力目录：实际注册工具、成长路线与同源状态策略解释。"""
from __future__ import annotations

import re

from typing import Optional

from app.core.qt.qt_compat import (
    QApplication, QComboBox, QDialog, QHBoxLayout, QLabel, QLayout,
    QLineEdit, QListWidget, QListWidgetItem, QProgressBar, QPushButton, QRect,
    QScrollArea, QSize, QSizePolicy, QSplitter, QWidget, Qt, Signal,
)



# ---------------------------------------------------------------- FlowLayout
class FlowLayout(QLayout):
    """按控件实际宽度自动换行的横排布局。

    QHBoxLayout 不支持换行，QGridLayout 需要预先知道列数。工具名长度差异很大
    （web_search 10 字符 vs aw_get_recent_activities 24 字符），固定列数必然
    出错 —— 会把长名裁掉或挤出边界，所以按 sizeHint 逐个塞，放不下就换行。

    实现参考 Qt 官方 "Flow Layout" 示例：接管 geometry 分配，
    不往 QLayout 里 addWidget（那会触发 QHBoxLayout 的自动布局）。
    """

    def __init__(self, parent=None, spacing: int = 5) -> None:
        super().__init__(parent)
        self._items: list = []
        self._h = 0
        self.setContentsMargins(0, 0, 0, 0)
        self.setSpacing(spacing)

    # ---- QLayout 接口 ----
    def addItem(self, item) -> None:  # noqa: N802 (Qt 命名)
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, idx):  # noqa: N802 (Qt 命名)
        return self._items[idx] if 0 <= idx < len(self._items) else None

    def takeAt(self, idx):  # noqa: N802 (Qt 命名)
        return self._items.pop(idx) if 0 <= idx < len(self._items) else None

    def expandingDirections(self):  # noqa: N802 (Qt 命名)
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:  # noqa: N802 (Qt 命名)
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802 (Qt 命名)
        return self._calc(width)[0]

    def setGeometry(self, rect) -> None:  # noqa: N802 (Qt 命名)
        super().setGeometry(rect)
        h, _rows = self._calc(rect.width())
        self._h = h
        x = rect.x()
        y = rect.y()
        line_h = 0
        for item in self._items:
            w = item.sizeHint().width()
            ih = item.sizeHint().height()
            if x + w > rect.right() + 1 and x > rect.x():
                x = rect.x()
                y = y + line_h + self.spacing()
                line_h = 0
            item.setGeometry(
                QRect(x, y, w, max(ih, line_h) if line_h else ih))
            x = x + w + self.spacing()
            line_h = max(line_h, ih)

    def sizeHint(self):  # noqa: N802 (Qt 命名)
        return self.minimumSize()

    def minimumSize(self):  # noqa: N802 (Qt 命名)
        sz = QSize()
        for item in self._items:
            sz = sz.expandedTo(item.sizeHint())
        m = self.contentsMargins()
        return QSize(sz.width() + m.left() + m.right(),
                     max(self._h, sz.height()) + m.top() + m.bottom())

    # ---- 内部 ----
    def _calc(self, width: int) -> tuple[int, int]:
        """按宽度算 (总高, 行数)。"""
        m = self.contentsMargins()
        avail = max(1, width - m.left() - m.right())
        x = m.left()
        y = m.top()
        line_h = 0
        rows = 1
        for item in self._items:
            w = item.sizeHint().width()
            h = item.sizeHint().height()
            if x + w > avail + m.left() and x > m.left():
                x = m.left()
                y += line_h + self.spacing()
                line_h = 0
                rows += 1
            x += w + self.spacing()
            line_h = max(line_h, h)
        return y + line_h + m.bottom(), rows


# 风险以中文语义呈现，避免依赖颜色辨认。
_RISK_LABEL = {
    "SAFE": "只读",
    "LOW": "轻改",
    "MEDIUM": "中等",
    "HIGH": "高危",
    "IRREVERSIBLE": "危险",
    "UNKNOWN": "扩展",
}


def _risk_label(risk: str) -> str:
    return _RISK_LABEL.get(risk, "扩展")


# ---------------------------------------------------------------- 工具功能说明
_MD_MARK = re.compile(r"[*`]")


def _short_desc(text: str, limit: int = 110) -> str:
    """把工具 description 压成 tooltip 里读得完的一句话。

    description 是写给 LLM 看的，里面混着 **粗体**、参数说明和换行，直接塞进
    Qt tooltip 会变成一大坨加粗号的黄框。这里先剥掉 Markdown 标记、压空白，
    再优先在句号/分号处收，超长才硬截断。
    """
    s = _MD_MARK.sub("", text or "").replace("\r", " ").replace("\n", " ")
    s = re.sub(r"\s+", " ", s).strip()
    if not s:
        return "暂无功能说明"
    for sep, tail in (("。", "。"), (";", "；"), (";", "；"), (". ", ".")):
        idx = s.find(sep)
        if 18 <= idx <= limit:
            return s[:idx] + tail
    if len(s) <= limit:
        return s
    return s[:limit].rstrip() + "…"


class LevelTimeline(QWidget):
    """可键盘操作、自动换行的等级导航。"""
    levelClicked = Signal(int)
    _STATE_STYLE = {
        "done": ("green", "green-bg"),
        "current": ("accent", "accent-bg"),
        "locked": ("faint", "surface-sunken"),
    }

    def __init__(self, levels, parent=None):
        super().__init__(parent)
        flow = FlowLayout(self, spacing=6)
        for lv, title, count, state in levels:
            button = QPushButton(f"Lv.{lv} · {count}")
            button.setProperty("levelState", state)
            button.setToolTip(f"{title} · {count} 个工具")
            button.setAccessibleName(f"查看等级 {lv} 的工具，{title}")
            button.clicked.connect(lambda _checked=False, n=lv: self.levelClicked.emit(n))
            flow.addWidget(button)


def build_tool_unlock_dialog(
    *, level: int, unlocked_display: set[str],
    level_to_tools: dict[int, list[tuple[str, str, str]]],
    rewards: dict[int, str], celebrate: dict[int, str],
    snapshot=None, budget_limits=None, exp_to_next: float | None = None,
    parent: Optional[QWidget] = None,
) -> QDialog:
    """工具名始终使用真实注册 ID；显示、搜索和策略查询共享同一目录。"""
    from app.ui import ui_style
    from app.ui.widgets.dialog_shell import FramelessDialog
    from app.agents.prompting.companion_policy import (
        Decision, evaluate_tool, build_budget_policy, build_proactive_policy,
    )
    from app.modules.pet.state import PetState

    screen = parent.screen() if parent is not None else QApplication.primaryScreen()
    available = screen.availableGeometry() if screen is not None else QRect(0, 0, 1024, 768)
    width, height = min(980, available.width() - 24), min(740, available.height() - 24)
    dlg = FramelessDialog(
        parent, title="工具与成长", subtitle="探索能力 · 查看解锁条件 · 理解决策原因",
        width=width, height=height, min_width=min(620, width), min_height=min(500, height),
        extra_flags=Qt.WindowType.WindowStaysOnTopHint,
    )
    dlg.setStyleSheet(ui_style.DIALOG_QSS + ui_style.UNLOCK_QSS)
    dlg.setWindowModality(Qt.WindowModality.ApplicationModal)
    body = dlg.body_layout
    body.setSpacing(10)
    max_level = PetState.max_level()
    all_tools = {name for entries in level_to_tools.values() for name, _, _ in entries}
    got = len(all_tools & unlocked_display)
    summary = QLabel(f"Lv.{level} / {max_level}     已解锁 {got} / {len(all_tools)} 项能力")
    summary.setObjectName("progress_text")
    body.addWidget(summary)
    progress = QProgressBar()
    progress.setObjectName("unlock_progress")
    progress.setRange(0, max(1, len(all_tools)))
    progress.setValue(got)
    progress.setTextVisible(False)
    progress.setFixedHeight(8)
    progress.setAccessibleName(f"已解锁 {got} 项，共 {len(all_tools)} 项")
    body.addWidget(progress)
    hint = QLabel((f"距离 Lv.{level + 1} 还需 {exp_to_next:g} 经验。" if exp_to_next is not None and level < max_level
                   else ("已达到最高等级。" if level >= max_level else "完成真实任务积累经验，逐步解锁能力。"))
                  + " 解锁后仍受基础权限、状态策略和操作确认约束。")
    hint.setObjectName("next_hint")
    hint.setToolTip(celebrate.get(level, ""))
    hint.setWordWrap(True)
    body.addWidget(hint)

    if snapshot is not None:
        proactive = build_proactive_policy(snapshot, {}, now=snapshot.captured_at)
        budget = build_budget_policy(snapshot, budget_limits)
        state_info = QLabel(
            f"心情 {snapshot.mood:.0f} · 饱食 {snapshot.satiety:.0f} · 好感 {snapshot.favor:.0f}"
            f"    ｜    执行预算 ×{budget.factor:g}，最多 {budget.max_tool_calls} 次工具调用\n"
            f"主动搭话上限 {proactive.daily_cap} 次/天，间隔 ×{proactive.interval_multiplier:g}；"
            "睡眠、免打扰等开关继续生效。状态只能收紧权限。")
        state_info.setObjectName("policy_summary")
        state_info.setWordWrap(True)
        state_info.setToolTip(f"状态版本 {snapshot.version}；{budget.reason}。打开窗口时采集，重新打开可刷新。")
        body.addWidget(state_info)

    levels = [(lv, rewards.get(lv, ""), len(level_to_tools.get(lv, [])),
               "current" if lv == level else "done" if lv < level else "locked")
              for lv in range(1, max_level + 1)]
    timeline = LevelTimeline(levels)
    body.addWidget(timeline)
    filters = QHBoxLayout()
    search = QLineEdit()
    search.setObjectName("tool_search")
    search.setPlaceholderText("搜索功能说明或工具名称…")
    search.setClearButtonEnabled(True)
    search.setAccessibleName("搜索工具")
    status = QComboBox()
    status.setObjectName("tool_status_filter")
    status.addItems(["全部状态", "已解锁", "待解锁"])
    status.setAccessibleName("工具解锁状态")
    level_filter = QComboBox()
    level_filter.setObjectName("tool_level_filter")
    level_filter.addItem("全部等级", 0)
    for lv in range(1, max_level + 1):
        level_filter.addItem(f"Lv.{lv}", lv)
    level_filter.setAccessibleName("工具等级")
    filters.addWidget(search, 1)
    filters.addWidget(status)
    filters.addWidget(level_filter)
    body.addLayout(filters)

    splitter = QSplitter(Qt.Orientation.Horizontal)
    tools_list = QListWidget()
    tools_list.setObjectName("tool_catalog")
    tools_list.setMinimumWidth(240)
    tools_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    splitter.addWidget(tools_list)
    detail_scroll = QScrollArea()
    detail_scroll.setWidgetResizable(True)
    detail_scroll.setMinimumWidth(230)
    detail_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    details = QLabel("选择一项工具，查看功能、解锁条件与当前决策原因。")
    details.setObjectName("tool_details")
    details.setTextFormat(Qt.TextFormat.PlainText)
    details.setWordWrap(True)
    details.setAlignment(Qt.AlignmentFlag.AlignTop)
    details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    details.setMargin(14)
    details.setMinimumWidth(0)
    details.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    detail_scroll.setWidget(details)
    splitter.addWidget(detail_scroll)
    splitter.setSizes([max(280, width - 360), 310])
    body.addWidget(splitter, 1)
    footer = QHBoxLayout()
    visible_count = QLabel()
    visible_count.setObjectName("tool_result_count")
    footer.addWidget(visible_count)
    footer.addStretch()
    close = QPushButton("完成")
    close.clicked.connect(dlg.accept)
    close.setObjectName("accent_btn")
    footer.addWidget(close)
    body.addLayout(footer)

    records = {}
    for lv, entries in sorted(level_to_tools.items()):
        for name, risk, desc in entries:
            unlocked = name in unlocked_display
            description = _short_desc(desc, 32)
            item = QListWidgetItem(f"{description}\nLv.{lv} · {_risk_label(risk)} · {'已解锁' if unlocked else '待解锁'}   {name}")
            item.setData(Qt.ItemDataRole.UserRole, name)
            item.setSizeHint(QSize(0, 62))
            item.setToolTip(f"{name}\n{_short_desc(desc, 220)}")
            tools_list.addItem(item)
            records[name] = (lv, risk, desc, unlocked)

    decision_text = {Decision.ALLOW: "允许", Decision.CONFIRM: "需要确认",
                     Decision.REJECT: "禁止", Decision.REFUSE: "本轮暂停"}

    def show_details(current, _previous=None):
        if current is None:
            details.setText("没有符合条件的工具，请调整搜索或筛选。")
            return
        name = current.data(Qt.ItemDataRole.UserRole)
        lv, risk, desc, unlocked = records[name]
        base = evaluate_tool(None, name)
        actual = evaluate_tool(snapshot, name)
        gate = decision_text[actual.decision] if unlocked else f"待解锁（需要 Lv.{lv}）"
        reason = actual.reason if unlocked else "等级尚未达到要求，本轮不会下发此工具。"
        details.setText(
            f"{_short_desc(desc, 70)}\n\n{name}\n"
            f"Lv.{lv} · {_risk_label(risk)}\n\n"
            f"当前决定：{gate}\n{reason}\n\n"
            f"基础权限：{decision_text[base.decision]}\n"
            "此处展示等级与状态约束，实际执行还会检查参数、白名单与本轮确认。\n\n"
            + (f"状态版本 {snapshot.version} · 心情 {snapshot.mood_band} / 饱食 {snapshot.satiety_band} / 好感 {snapshot.favor_band}\n"
               "状态取自打开窗口时的同一快照。\n\n" if snapshot is not None else "当前未接入桌宠状态。\n\n")
            + _short_desc(desc, 500))
        details.setToolTip(f"规则：{actual.rule_id}；{reason}")

    def filter_tools(*_args):
        query = search.text().strip().casefold()
        visible = []
        for i in range(tools_list.count()):
            item = tools_list.item(i)
            name = item.data(Qt.ItemDataRole.UserRole)
            lv, risk, desc, unlocked = records[name]
            match = ((not query or query in f"{name} {desc} {_risk_label(risk)}".casefold())
                     and (status.currentIndex() == 0 or unlocked == (status.currentIndex() == 1))
                     and (level_filter.currentData() in (0, lv)))
            item.setHidden(not match)
            if match:
                visible.append(item)
        visible_count.setText(f"显示 {len(visible)} / {tools_list.count()} 项")
        if tools_list.currentItem() not in visible:
            tools_list.setCurrentItem(visible[0] if visible else None)
        if not visible:
            show_details(None)

    search.textChanged.connect(filter_tools)
    status.currentIndexChanged.connect(filter_tools)
    level_filter.currentIndexChanged.connect(filter_tools)
    timeline.levelClicked.connect(lambda lv: level_filter.setCurrentIndex(level_filter.findData(lv)))
    tools_list.currentItemChanged.connect(show_details)
    filter_tools()
    dlg.resize(width, height)
    dlg.move(available.center() - dlg.rect().center())
    return dlg
