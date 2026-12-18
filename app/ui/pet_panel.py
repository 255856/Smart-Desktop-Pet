"""桌宠的陪伴、装扮与消息面板。"""
from __future__ import annotations

import logging
import math

from app.core.qt.qt_compat import (
    QApplication, QEvent, QComboBox, QFrame, QGridLayout, QGuiApplication, QHBoxLayout, QLabel, QPoint, QPushButton,
    QScrollArea, QSizePolicy, QTabWidget, Qt, QTimer, QVBoxLayout, QWidget,
    event_global_pos,
)
from app.ui import ui_style

log = logging.getLogger(__name__)


PET_GAMES = (("gomoku", "五子棋"), ("xiangqi", "中国象棋"), ("werewolf", "狼人杀"))


def food_label(item):
    price = float(item.price or 0)
    return f"{item.name} · {price:g} 金币" if price else f"{item.name} · 免费"


class PetPanel(QWidget):
    def __init__(self, pet):
        # Chromium 会抢走 Popup 的鼠标抓取；工具窗口由下面的事件过滤器收起。
        super().__init__(pet, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.NoDropShadowWindowHint)
        self.pet = pet
        self.setObjectName("pet_panel")
        self.setWindowTitle("桌宠面板")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFixedSize(404, 560)
        self._renderer = None
        self._outfit_buttons = []
        self.setStyleSheet(ui_style.DIALOG_QSS + ui_style.WINDOW_CARD_QSS + """
            QWidget#pet_panel { background:transparent; border:0; }
            QWidget#pet_panel QPushButton { font-size:9pt; padding:9px 8px; border-radius:9px; }
            QComboBox { color:@text; background:@input-bg; border:1px solid @border;
                border-radius:6px; padding:4px 8px; }
            QComboBox:focus { border-color:@accent; }
            QComboBox QAbstractItemView { color:@text; background:@surface;
                selection-color:@text; selection-background-color:@accent-bg; }
            QTabWidget::pane { border:0; background:transparent; }
            QTabBar::tab { background:transparent; border:0; border-bottom:2px solid transparent;
                color:@sub; padding:10px 14px; margin:0; border-radius:0; }
            QTabBar::tab:selected { background:transparent; color:@accent;
                border-bottom-color:@accent; }
            QPushButton:checked { background:@accent-bg; color:@accent;
                border-color:@accent-lt; }
            QScrollArea, QScrollArea>QWidget>QWidget { background:transparent; border:0; }
        """)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        card = QFrame()
        card.setObjectName("window_card")
        layout.addWidget(card)
        body = QVBoxLayout(card)
        body.setContentsMargins(18, 18, 18, 18)
        body.setSpacing(12)
        header = QHBoxLayout()
        self.title = QLabel()
        self.title.setMinimumWidth(0)
        self.title.setWordWrap(True)
        self.title.setStyleSheet("font-size:15pt;font-weight:600;color:@text;")
        header.addWidget(self.title, 1)
        self.balance = QLabel()
        self.balance.setStyleSheet("font-size:10pt;color:@sub;")
        header.addWidget(self.balance)
        close = QPushButton("×")
        close.setObjectName("ghost_btn")
        close.setAccessibleName("收起桌宠面板")
        close.setFixedWidth(36)
        close.clicked.connect(self.hide)
        header.addWidget(close)
        body.addLayout(header)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        self.summary.setStyleSheet("color:@sub;font-size:9pt;")
        body.addWidget(self.summary)
        self.tabs = QTabWidget()
        self.tabs.setAccessibleName("桌宠面板分类")
        self.tabs.tabBar().setExpanding(True)
        self.tabs.tabBar().setDrawBase(False)
        self.tabs.setDocumentMode(True)
        body.addWidget(self.tabs, 1)
        footer = QHBoxLayout()
        self._button(footer, "打开控制台", lambda: self._leave(pet.open_settings_requested.emit))
        self._button(footer, "隐藏", lambda: (self.hide(), pet.hide()))
        quit_signal = getattr(pet, "quit_requested", None)
        if quit_signal is not None:
            self._button(footer, "退出", quit_signal.emit)
        for index in range(footer.count()):
            footer.itemAt(index).widget().setObjectName("ghost_btn")
        body.addLayout(footer)
        self._messages_page = None
        self.tabs.currentChanged.connect(self._refresh_messages)
        self._timer = QTimer(self)
        self._timer.setInterval(10000)
        self._timer.timeout.connect(self._refresh_summary)
        self._timer.timeout.connect(self._refresh_messages)

    def _page(self, title):
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.Shape.NoFrame)
        area.setMinimumSize(0, 0)
        area.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        content = QWidget()
        content.setObjectName("petPanelPage")
        content.setStyleSheet("QWidget#petPanelPage{background:transparent;}")
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 16, 4, 8)
        layout.setSpacing(10)
        area.setWidget(content)
        self.tabs.addTab(area, title)
        return layout

    @staticmethod
    def _button(layout, text, callback, *, enabled=True, primary=False):
        button = QPushButton(text)
        button.setMinimumHeight(42)
        button.setMinimumWidth(0)
        button.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        button.setToolTip(text)
        button.setAccessibleName(text)
        button.setEnabled(enabled)
        if primary:
            button.setObjectName("accent_btn")
        button.clicked.connect(callback)
        if isinstance(layout, QGridLayout):
            index = layout.count()
            layout.addWidget(button, index // 2, index % 2)
        else:
            layout.addWidget(button)
        return button

    @staticmethod
    def _grid(layout):
        grid = QGridLayout()
        grid.setSpacing(8)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        layout.addLayout(grid)
        return grid

    @staticmethod
    def _label(layout, text):
        label = QLabel(text)
        label.setWordWrap(True)
        label.setStyleSheet("color:@sub;font-size:9pt;")
        layout.addWidget(label)
        return label

    @staticmethod
    def _reading(value, *, money=False):
        try:
            number = float(value)
        except (ValueError, TypeError):
            return "—"
        if not math.isfinite(number):
            return "—"
        return f"{number:g}" if money else f"{number:.0f}"

    def _refresh_summary(self):
        self.title.setText(self.pet._pet_name())
        snapshot_fn = getattr(self.pet, "companion_snapshot_fn", None)
        try:
            snapshot = snapshot_fn() if callable(snapshot_fn) else {}
            state = snapshot.get("pet") or {}
            self.balance.setText(
                f"Lv.{self._reading(state.get('level'))}    {self._reading(state.get('money'), money=True)} 金币")
            metrics = [("心情", "feeling"), ("体力", "strength"),
                       ("饱食", "strength_food"), ("饮水", "strength_drink")]
            self.summary.setText("    ·    ".join(
                f"{label} {self._reading(state.get(key))}" for label, key in metrics))
        except Exception:
            self.balance.clear()
            self.summary.setText("状态暂不可用")
        if hasattr(self, "_checkin_button"):
            try:
                status = getattr(self.pet, "checkin_status_fn", None)
                checked = bool(status()) if callable(status) else False
                text = "今日已签到" if checked else "每日签到 · +100 金币"
            except Exception:
                checked, text = True, "暂时无法签到"
            self._checkin_button.setText(text)
            self._checkin_button.setToolTip(text)
            self._checkin_button.setAccessibleName(text)
            self._checkin_button.setEnabled(not checked)

    def rebuild(self):
        current = max(0, self.tabs.currentIndex())
        scrolls = [self.tabs.widget(i).verticalScrollBar().value() for i in range(self.tabs.count())]
        self._messages_page = None
        while self.tabs.count():
            widget = self.tabs.widget(0)
            self.tabs.removeTab(0)
            widget.deleteLater()
        pet, renderer = self.pet, self.pet.renderer
        self._renderer = renderer
        self._outfit_buttons.clear()
        companion = self._page("陪伴")
        daily = self._grid(companion)
        self._button(daily, "聊一会儿", lambda: self._leave(pet.chat_requested.emit), primary=True)

        if hasattr(pet, "toggle_chat_input"):
            self._button(daily, "快捷输入", lambda: self._leave(lambda: pet.toggle_chat_input(True)))

        def checkin():
            pet.checkin_requested.emit()
            QTimer.singleShot(0, self._refresh_summary)
        self._checkin_button = self._button(daily, "每日签到 · +100 金币", checkin)
        self._refresh_summary()
        self._build_foods(companion)
        self._label(companion, "一起玩")
        games = self._grid(companion)
        for game_id, label in PET_GAMES:
            self._button(games, label, lambda _=False, key=game_id: self._leave(lambda: pet.game_requested.emit(key)))
        companion.addStretch()

        outfit = self._page("装扮")
        emotions = renderer.get_emotion_options() if renderer else []
        if emotions:
            self._label(outfit, "表情")
            grid = self._grid(outfit)
            for name, label in emotions:
                self._button(grid, label, lambda _=False, n=name: pet.animator.set_emotion(n))
        groups = renderer.get_menu_groups() if renderer else []
        for group in groups:
            if group.get("kind") in {"emotion", "action"}:
                continue
            self._label(outfit, group["label"])
            grid = self._grid(outfit)
            for item_id, label in group.get("items", []):
                def activate(_=False, gid=group["id"], iid=item_id):
                    callback = getattr(pet, "appearance_selected", renderer.activate_menu_item)
                    callback(gid, iid)
                    self._refresh_outfit()
                button = self._button(grid, label, activate)
                button.setCheckable(True)
                self._outfit_buttons.append((button, group["id"], item_id))
        if not emotions and not groups:
            self._label(outfit, "当前模型没有可切换的装扮。")
        outfit.addStretch()

        messages = self._page("消息")
        self._messages_layout = messages
        self._message_signature = None
        self._messages_page = self.tabs.widget(self.tabs.count() - 1)
        self._refresh_outfit()
        self.tabs.setCurrentIndex(min(current, self.tabs.count()-1))
        def restore_scrolls():
            for i, value in enumerate(scrolls):
                if i < self.tabs.count():
                    self.tabs.widget(i).verticalScrollBar().setValue(value)
        QTimer.singleShot(0, restore_scrolls)

    def _refresh_messages(self):
        if not self.isVisible() or self._messages_page is None or self.tabs.currentWidget() is not self._messages_page:
            return
        try:
            fn = getattr(self.pet, "notification_summary_fn", None)
            data = fn() if callable(fn) else None
            if not isinstance(data, dict):
                data = {"error": True}
        except Exception:
            data = {"error": True}
        if data == self._message_signature:
            return
        self._message_signature = data
        messages = self._messages_layout
        while messages.count():
            item = messages.takeAt(0)
            if item.widget():
                item.widget().hide()
                item.widget().deleteLater()
        if data.get("error"):
            self._label(messages, "暂时无法读取消息，请打开收件箱重试。")
        else:
            self._label(messages, f"{data.get('counts', {}).get('unread', 0)} 条未读消息")
            for item in data.get("items", []):
                self._button(messages, item["title"], lambda: self._leave(self.pet.inbox_requested.emit))
            if not data.get("items"):
                self._label(messages, "还没有消息，提醒与任务结果会保存在收件箱。")
        messages.addStretch()
        self._button(messages, "打开收件箱", lambda: self._leave(self.pet.inbox_requested.emit), primary=True)

    def _leave(self, callback):
        self.hide()
        callback()

    def _refresh_outfit(self):
        renderer = self.pet.renderer
        active = getattr(renderer, "get_active_items", lambda: set())() if renderer else set()
        selections = getattr(renderer, "get_appearance_selection", lambda: {})() if renderer else {}
        for button, group, item in self._outfit_buttons:
            button.setChecked(item in active or selections.get(group) == item)

    def _build_foods(self, layout):
        self._label(layout, "喂食与饮水")
        store = getattr(self.pet, "food_store", None)
        groups = store.grouped() if store and store.items else []
        if not groups:
            eat = getattr(self.pet, "_on_eat_menu", None)
            self._button(layout, "吃点东西", eat or (lambda: None), enabled=callable(eat))
            return
        categories = QComboBox()
        categories.setAccessibleName("食物分类")
        categories.addItems([label for label, _ in groups])
        layout.addWidget(categories)
        foods = QWidget()
        grid = QGridLayout(foods)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(8)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        layout.addWidget(foods)
        def populate(index):
            while grid.count():
                widget = grid.takeAt(0).widget()
                if widget:
                    widget.hide()
                    widget.deleteLater()
            for item in groups[index][1]:
                text = food_label(item)
                def feed(_=False, selected=item):
                    self.pet._on_feed_picked(selected)
                    self._refresh_summary()
                button = self._button(grid, text, feed)
                button.setToolTip(text + ("\n" + item.desc if item.desc else ""))
        categories.currentIndexChanged.connect(populate)
        populate(0)

    def open_near(self, position: QPoint | None):
        # 打开、签到、切换装扮不销毁按钮，避免 mouse press/release 之间接收者消失。
        if not self.tabs.count() or self._renderer is not self.pet.renderer:
            self.rebuild()
        else:
            self._refresh_summary()
            self._refresh_outfit()
            self._refresh_messages()
        anchor = self.pet.frameGeometry()
        point = position if position is not None else anchor.center()
        screen = QGuiApplication.screenAt(point) or QGuiApplication.primaryScreen()
        if screen:
            bounds = screen.availableGeometry().adjusted(8, 8, -8, -8)
            self.setFixedSize(min(404, bounds.width()), min(560, bounds.height()))
            if position is None:
                # 从操作栏打开时优先摆在桌宠旁边，避免盖住角色。
                right = anchor.right() + 6
                x = right if right + self.width() <= bounds.right() else anchor.left() - self.width() - 6
                y = anchor.top()
            else:
                x = position.x() if position.x()+self.width() <= bounds.right() else position.x()-self.width()
                y = position.y()
            y = min(y, bounds.bottom()-self.height()+1)
            self.move(max(bounds.left(), x), max(bounds.top(), y))
        self.show()
        self.raise_()
        self.activateWindow()
        self._timer.start()

    def hideEvent(self, event):
        self._timer.stop()
        QApplication.instance().removeEventFilter(self)
        super().hideEvent(event)

    def showEvent(self, event):
        super().showEvent(event)
        self._refresh_messages()
        QApplication.instance().installEventFilter(self)

    def eventFilter(self, obj, event):
        if self.isVisible():
            if event.type() == QEvent.Type.MouseButtonPress:
                inside = obj is self or (isinstance(obj, QWidget) and self.isAncestorOf(obj))
                if not inside and not self.frameGeometry().contains(event_global_pos(event)):
                    self.hide()
            elif event.type() == QEvent.Type.WindowDeactivate and obj is self:
                popup = QApplication.activePopupWidget()
                if popup is None or popup is self or not self.isAncestorOf(popup):
                    self.hide()
        return super().eventFilter(obj, event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.hide()
        else:
            super().keyPressEvent(event)
