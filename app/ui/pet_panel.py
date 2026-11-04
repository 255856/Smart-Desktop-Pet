"""桌宠的陪伴、装扮、动作与消息面板。"""
from __future__ import annotations

import logging

from app.core.qt_compat import (
    QFrame, QGuiApplication, QHBoxLayout, QLabel, QMenu, QPoint, QPushButton,
    QScrollArea, QTabWidget, Qt, QTimer, QVBoxLayout, QWidget,
)
from app.ui import ui_style

log = logging.getLogger(__name__)


class PetPanel(QWidget):
    def __init__(self, pet):
        super().__init__(pet, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint)
        self.pet = pet
        self.setObjectName("pet_panel")
        self.setWindowTitle("桌宠面板")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.resize(384, 520)
        self.setStyleSheet(ui_style.DIALOG_QSS + ui_style.WINDOW_CARD_QSS)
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
        body.addWidget(self.tabs, 1)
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
        layout.setContentsMargins(12, 16, 12, 12)
        layout.setSpacing(10)
        area.setWidget(content)
        self.tabs.addTab(area, title)
        return layout

    @staticmethod
    def _button(layout, text, callback, *, enabled=True, primary=False):
        button = QPushButton(text)
        button.setMinimumHeight(36)
        button.setAccessibleName(text)
        button.setEnabled(enabled)
        if primary:
            button.setObjectName("accent_btn")
        button.clicked.connect(callback)
        layout.addWidget(button)
        return button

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
                f"Lv.{state.get('level', 1)}   ·   金币 {float(state.get('money', 0)):g}\n"
                f"心情 {float(state.get('feeling', 0)):g}   ·   饱食 {float(state.get('strength_food', 0)):g}")
        except Exception:
            self.summary.setText("状态暂不可用")

    def rebuild(self):
        current = max(0, self.tabs.currentIndex())
        while self.tabs.count():
            widget = self.tabs.widget(0)
            self.tabs.removeTab(0)
            widget.deleteLater()
        self._refresh_summary()
        pet, renderer = self.pet, self.pet.renderer
        companion = self._page("陪伴")
        self._button(companion, "聊一会儿", pet.chat_requested.emit, primary=True)
        checked = bool(pet.checkin_status_fn()) if callable(getattr(pet, "checkin_status_fn", None)) else False
        def checkin():
            pet.checkin_requested.emit()
            self.rebuild()
        self._button(companion, "今日已签到" if checked else "每日签到 · +100 金币", checkin, enabled=not checked)
        feed = self._button(companion, "喂食与饮水", self._show_feed)
        self._feed_button = feed
        rtype = renderer.get_renderer_type() if renderer else "sprite"
        if rtype != "live2d":
            self._button(companion, "休息", pet.animator.set_sleep)
            self._button(companion, "醒来", pet.animator.set_wake)
        companion.addStretch()
        self._button(companion, "打开控制台", pet.open_settings_requested.emit)

        outfit = self._page("装扮")
        emotions = renderer.get_emotion_options() if renderer else []
        if emotions:
            self._label(outfit, "表情")
            for name, label in emotions:
                self._button(outfit, label, lambda _=False, n=name: pet.animator.set_emotion(n))
        if renderer and getattr(renderer, "supports_hairstyles", lambda: False)():
            self._label(outfit, "发型")
            for name, label in renderer.get_hairstyle_options():
                self._button(outfit, label, lambda _=False, n=name: pet.animator.set_hairstyle(n))
        groups = renderer.get_menu_groups() if renderer else []
        for group in groups:
            if group.get("kind") in {"emotion", "hairstyle"}:
                continue
            self._label(outfit, group["label"])
            for item_id, label in group.get("items", []):
                def activate(_=False, gid=group["id"], iid=item_id):
                    renderer.activate_menu_item(gid, iid)
                    self.rebuild()
                button = self._button(outfit, label, activate)
                active = getattr(renderer, "get_active_items", lambda: [])()
                button.setCheckable(True)
                button.setChecked(item_id in active)
        if not emotions and not groups:
            self._label(outfit, "当前模型没有可切换的装扮。")
        outfit.addStretch()

        actions = self._page("动作")
        if rtype == "live2d":
            for name, label in renderer.get_play_options():
                self._button(actions, label, lambda _=False, n=name: pet.animator.play_animation(n))
            for item in renderer.get_custom_actions():
                self._button(actions, item.get("name") or "自定义动作",
                             lambda _=False, key=item["id"]: pet.animator.play_custom_action(key))
        else:
            for label, callback in (("转圈", pet.animator.play_spin), ("伸懒腰", pet.animator.play_stretch),
                                    ("起跳", pet.animator.play_jump), ("游泳", pet.animator.play_swim)):
                self._button(actions, label, callback)
        self._label(actions, "一起玩")
        for game_id, label in (("gomoku", "五子棋"), ("xiangqi", "中国象棋"), ("werewolf", "狼人杀")):
            self._button(actions, label, lambda _=False, key=game_id: pet.game_requested.emit(key))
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

    def _show_feed(self):
        menu = QMenu(self)
        self.pet._build_feed_menu(menu)
        ui_style.style_menu(menu)
        menu.exec(self._feed_button.mapToGlobal(QPoint(0, self._feed_button.height())))
        self._refresh_summary()

    def open_near(self, position: QPoint):
        self.rebuild()
        screen = QGuiApplication.screenAt(position) or QGuiApplication.primaryScreen()
        if screen:
            bounds = screen.availableGeometry().adjusted(8, 8, -8, -8)
            self.resize(min(384, bounds.width()), min(520, bounds.height()))
            x = position.x() if position.x()+self.width() <= bounds.right() else position.x()-self.width()
            y = min(position.y(), bounds.bottom()-self.height()+1)
            self.move(max(bounds.left(), x), max(bounds.top(), y))
        self.show()
        self.raise_()
        self._timer.start()

    def hideEvent(self, event):
        self._timer.stop()
        super().hideEvent(event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.hide()
        else:
            super().keyPressEvent(event)
