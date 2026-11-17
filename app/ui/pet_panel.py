"""桌宠的陪伴、装扮、动作与消息面板。"""
from __future__ import annotations

import logging

from app.core.qt.qt_compat import (
    QApplication, QEvent, QComboBox, QFrame, QGridLayout, QGuiApplication, QHBoxLayout, QLabel, QPoint, QPushButton,
    QScrollArea, QSizePolicy, QTabWidget, Qt, QTimer, QVBoxLayout, QWidget,
    event_global_pos,
)
from app.ui import ui_style

log = logging.getLogger(__name__)


class PetPanel(QWidget):
    def __init__(self, pet):
        super().__init__(pet, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self.pet = pet
        self.setObjectName("pet_panel")
        self.setWindowTitle("桌宠面板")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.resize(404, 560)
        self.setStyleSheet(ui_style.DIALOG_QSS + ui_style.WINDOW_CARD_QSS + f"""
            QWidget#pet_panel QPushButton {{ font-size:9pt; padding:9px 8px; border-radius:9px; }}
            QTabWidget::pane {{ border:0; background:transparent; }}
            QTabBar::tab {{ background:transparent; border:0; border-bottom:2px solid transparent;
                color:{ui_style.TEXT_SUB}; padding:10px 14px; margin:0; border-radius:0; }}
            QTabBar::tab:selected {{ background:transparent; color:{ui_style.ACCENT};
                border-bottom-color:{ui_style.ACCENT}; }}
            QPushButton:checked {{ background:{ui_style.ACCENT_BG}; color:{ui_style.ACCENT};
                border-color:{ui_style.ACCENT_LT}; }}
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
        mark = QLabel("♡")
        mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
        mark.setFixedSize(38, 38)
        mark.setStyleSheet(f"background:{ui_style.ACCENT_BG};color:{ui_style.ACCENT};border-radius:11px;font-size:20pt;")
        header.addWidget(mark)
        self.title = QLabel()
        self.title.setMinimumWidth(0)
        self.title.setWordWrap(True)
        self.title.setStyleSheet(f"font-size:15pt;font-weight:600;color:{ui_style.TEXT};")
        header.addWidget(self.title, 1)
        close = QPushButton("×")
        close.setObjectName("ghost_btn")
        close.setAccessibleName("收起桌宠面板")
        close.setFixedWidth(36)
        close.clicked.connect(self.hide)
        header.addWidget(close)
        body.addLayout(header)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        self.summary.setStyleSheet(f"color:{ui_style.TEXT_SUB};font-size:9pt;")
        body.addWidget(self.summary)
        self.tabs = QTabWidget()
        self.tabs.setAccessibleName("桌宠面板分类")
        self.tabs.tabBar().setExpanding(True)
        self.tabs.setDocumentMode(True)
        body.addWidget(self.tabs, 1)
        footer = QHBoxLayout()
        self._button(footer, "打开控制台", pet.open_settings_requested.emit)
        self._button(footer, "隐藏", lambda: (self.hide(), pet.hide()))
        quit_signal = getattr(pet, "quit_requested", None)
        if quit_signal is not None:
            self._button(footer, "退出", quit_signal.emit)
        body.addLayout(footer)
        self._timer = QTimer(self)
        self._timer.setInterval(10000)
        self._timer.timeout.connect(self._refresh_summary)

    def _page(self, title):
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.Shape.NoFrame)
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
        label.setStyleSheet(f"color:{ui_style.TEXT_SUB};font-size:9pt;")
        layout.addWidget(label)
        return label

    def _refresh_summary(self):
        self.title.setText(self.pet._pet_name())
        snapshot_fn = getattr(self.pet, "companion_snapshot_fn", None)
        try:
            snapshot = snapshot_fn() if callable(snapshot_fn) else {}
            state = snapshot.get("pet") or {}
            self.summary.setText(
                f"Lv.{state.get('level', 1)}   ·   金币 {float(state.get('money', 0)):g}   ·   "
                f"心情 {float(state.get('feeling', 0)):g}   ·   饱食 {float(state.get('strength_food', 0)):g}")
        except Exception:
            self.summary.setText("状态暂不可用")

    def rebuild(self):
        current = max(0, self.tabs.currentIndex())
        scrolls = [self.tabs.widget(i).verticalScrollBar().value() for i in range(self.tabs.count())]
        while self.tabs.count():
            widget = self.tabs.widget(0)
            self.tabs.removeTab(0)
            widget.deleteLater()
        self._refresh_summary()
        pet, renderer = self.pet, self.pet.renderer
        companion = self._page("陪伴")
        daily = self._grid(companion)
        self._button(daily, "聊一会儿", pet.chat_requested.emit, primary=True)
        checked = bool(pet.checkin_status_fn()) if callable(getattr(pet, "checkin_status_fn", None)) else False
        def checkin():
            pet.checkin_requested.emit()
            self.rebuild()
        self._button(daily, "今日已签到" if checked else "每日签到 · +100 金币", checkin, enabled=not checked)
        rtype = renderer.get_renderer_type() if renderer else "sprite"
        if rtype != "live2d":
            self._button(daily, "休息", pet.animator.set_sleep)
            self._button(daily, "醒来", pet.animator.set_wake)
        self._build_foods(companion)
        companion.addStretch()

        outfit = self._page("装扮")
        emotions = renderer.get_emotion_options() if renderer else []
        if emotions:
            self._label(outfit, "表情")
            grid = self._grid(outfit)
            for name, label in emotions:
                self._button(grid, label, lambda _=False, n=name: pet.animator.set_emotion(n))
        if renderer and getattr(renderer, "supports_hairstyles", lambda: False)():
            self._label(outfit, "发型")
            grid = self._grid(outfit)
            for name, label in renderer.get_hairstyle_options():
                self._button(grid, label, lambda _=False, n=name: pet.animator.set_hairstyle(n))
        groups = renderer.get_menu_groups() if renderer else []
        for group in groups:
            if group.get("kind") in {"emotion", "hairstyle"}:
                continue
            self._label(outfit, group["label"])
            grid = self._grid(outfit)
            for item_id, label in group.get("items", []):
                def activate(_=False, gid=group["id"], iid=item_id):
                    renderer.activate_menu_item(gid, iid)
                    self.rebuild()
                button = self._button(grid, label, activate)
                active = getattr(renderer, "get_active_items", lambda: [])()
                button.setCheckable(True)
                button.setChecked(item_id in active)
        if not emotions and not groups:
            self._label(outfit, "当前模型没有可切换的装扮。")
        outfit.addStretch()

        actions = self._page("动作")
        motions = self._grid(actions)
        if rtype == "live2d":
            for name, label in renderer.get_play_options():
                self._button(motions, label, lambda _=False, n=name: pet.animator.play_animation(n))
            for item in renderer.get_custom_actions():
                self._button(motions, item.get("name") or "自定义动作",
                             lambda _=False, key=item["id"]: pet.animator.play_custom_action(key))
        else:
            for label, callback in (("转圈", pet.animator.play_spin), ("伸懒腰", pet.animator.play_stretch),
                                    ("起跳", pet.animator.play_jump), ("游泳", pet.animator.play_swim)):
                self._button(motions, label, callback)
        self._label(actions, "一起玩")
        games = self._grid(actions)
        for game_id, label in (("gomoku", "五子棋"), ("xiangqi", "中国象棋"), ("werewolf", "狼人杀")):
            self._button(games, label, lambda _=False, key=game_id: pet.game_requested.emit(key))
        actions.addStretch()

        messages = self._page("消息")
        try:
            fn = getattr(pet, "notification_summary_fn", None)
            data = fn() if callable(fn) else {}
            self._label(messages, f"{data.get('counts', {}).get('unread', 0)} 条未读消息")
            for item in data.get("items", []):
                self._button(messages, item["title"], pet.inbox_requested.emit)
            if not data.get("items"):
                self._label(messages, "还没有消息，提醒与任务结果会保存在收件箱。")
        except Exception:
            self._label(messages, "暂时无法读取消息，请打开收件箱重试。")
        messages.addStretch()
        self._button(messages, "打开收件箱", pet.inbox_requested.emit, primary=True)
        self.tabs.setCurrentIndex(min(current, self.tabs.count()-1))
        def restore_scrolls():
            for i, value in enumerate(scrolls):
                if i < self.tabs.count():
                    self.tabs.widget(i).verticalScrollBar().setValue(value)
        QTimer.singleShot(0, restore_scrolls)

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
                price = float(item.price or 0)
                text = f"{item.name} · {price:g} 金币" if price else f"{item.name} · 免费"
                def feed(_=False, selected=item):
                    self.pet._on_feed_picked(selected)
                    self._refresh_summary()
                button = self._button(grid, text, feed)
                button.setToolTip(text + ("\n" + item.desc if item.desc else ""))
        categories.currentIndexChanged.connect(populate)
        populate(0)

    def open_near(self, position: QPoint):
        self.rebuild()
        screen = QGuiApplication.screenAt(position) or QGuiApplication.primaryScreen()
        if screen:
            bounds = screen.availableGeometry().adjusted(8, 8, -8, -8)
            self.resize(min(404, bounds.width()), min(560, bounds.height()))
            x = position.x() if position.x()+self.width() <= bounds.right() else position.x()-self.width()
            y = min(position.y(), bounds.bottom()-self.height()+1)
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
