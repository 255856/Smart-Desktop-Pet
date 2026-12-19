"""右键展开的输入栏和操作栏。两条栏之间的桌面仍然可以点穿。"""
from __future__ import annotations

import logging

from app.core.qt.qt_compat import (
    QApplication, QEvent, QFrame, QGuiApplication, QHBoxLayout, QLineEdit,
    QMenu, QObject, QPoint, QSizePolicy, Qt, QToolButton, QVBoxLayout, QWidget,
)
from app.ui import ui_style
from app.ui.pet_panel import PET_GAMES, food_label

log = logging.getLogger(__name__)

_BAR_STYLE = """
QFrame#petBar {
    background: @card; border: 1px solid @border; border-radius: 9px;
}
QLineEdit {
    background: @input-bg; color: @text; border: 1px solid @field-border;
    padding: 0 7px; border-radius: 5px; font-size: %(input)dpx;
    selection-background-color: @accent; selection-color: @bg;
}
QLineEdit:focus { border-color: @accent-lt; }
QToolButton {
    background: transparent; color: @text; padding: 0; border: 1px solid transparent;
    border-radius: 5px; font-size: %(button)dpx;
}
QToolButton:focus { border-color: @accent-lt; }
QToolButton:hover { color: @accent-d; background: @accent-bg; }
QToolButton:pressed { background: @accent-bg-d; }
QToolButton#send { background: @accent; color: @bg; font-weight: bold; }
QToolButton#send:hover, QToolButton#send:pressed { background: @accent-d; }
QToolButton#send:disabled { background: @accent-bg; color: @accent-d; }
QToolButton#minor { font-size: %(minor)dpx; color: @sub; }
QToolButton#minor:hover { color: @accent-d; }
"""


class _HoldButton(QToolButton):
    def hitButton(self, pos):
        # 普通按钮拖出边界就触发 released，录音要等到真正松手。
        return self.isDown() or super().hitButton(pos)


def _bar(pet, title):
    # 不用 Popup 抓取鼠标，避免跨过透明区或切换到子菜单时关闭。
    flags = (Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
             | Qt.WindowType.NoDropShadowWindowHint)
    bar = QWidget(pet, flags)
    bar.setWindowTitle(title)
    bar.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    bar.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    # 透明顶层在 Windows 上会跳过背景绘制，圆角底板由内部的 QFrame 负责。
    card = QFrame(bar)
    card.setObjectName("petBar")
    layout = QVBoxLayout(bar)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.addWidget(card)
    return bar, card


def _button(row, title, callback=None, *, minor=False, hold=False):
    button = _HoldButton() if hold else QToolButton()
    button.setText(title)
    button.setAccessibleName(title)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    button.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
    if minor:
        button.setObjectName("minor")
    if callback:
        button.clicked.connect(lambda _checked=False: callback())
    row.addWidget(button)
    return button


class PetControls(QObject):
    def __init__(self, pet):
        super().__init__(pet)
        self.pet = pet
        self.menu = None
        self.top, self.composer = _bar(pet, "快捷输入")
        self.bottom, self.actions = _bar(pet, "桌宠操作")
        self._layout_width = None
        self._build_input(self.composer)
        row = QHBoxLayout(self.actions)
        row.setContentsMargins(3, 3, 3, 3)
        row.setSpacing(0)
        for title, populate in (("投喂", self._foods), ("面板", None), ("互动", self._play),
                                ("自定", self._appearance), ("系统", self._system)):
            button = _button(row, title)
            row.setStretch(row.count() - 1, 1)
            if populate is None:
                button.clicked.connect(self._panel)
            else:
                button.clicked.connect(lambda _=False, b=button, fn=populate: self._popup(b, fn))

    def _build_input(self, composer):
        pet = self.pet
        layout = QVBoxLayout(composer)
        layout.setContentsMargins(5, 5, 5, 3)
        layout.setSpacing(2)
        main = QHBoxLayout()
        main.setSpacing(5)
        layout.addLayout(main)
        self.input = QLineEdit()
        self.input.setPlaceholderText("和桌宠说…")
        self.input.setAccessibleName("快捷输入，回车发送，Esc 收起")
        self.input.setMaxLength(2000)
        self.input.setMinimumWidth(0)
        main.addWidget(self.input, 1)
        self.send = _button(main, "发送", pet._on_chat_input_sent)
        self.send.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.send.setObjectName("send")
        self.send.setEnabled(False)
        self.input.textChanged.connect(lambda text: self.send.setEnabled(bool(text.strip())))
        self.input.textEdited.connect(pet.chat_input_edited.emit)
        self.input.returnPressed.connect(pet._on_chat_input_sent)

        row = QHBoxLayout()
        row.setSpacing(0)
        layout.addLayout(row, 1)
        self.mic = _button(row, "按住说话", minor=True, hold=True)
        self.mic.setToolTip("松开后本地识别并发送，Esc 取消，保留文字草稿")
        self.mic.pressed.connect(pet.mic_pressed.emit)
        self.mic.released.connect(pet.mic_released.emit)
        stop = _button(row, "停止", pet.stop_requested.emit, minor=True)
        stop.setToolTip("停止当前回复或朗读")
        _button(row, "聊天记录", lambda: self._run(pet.chat_requested.emit), minor=True)
        for index, stretch in enumerate((4, 3, 4)):
            row.setStretch(index, stretch)

    @property
    def visible(self):
        return self.top.isVisible() or self.bottom.isVisible() or self.pet._status_visible

    def _fit_bars(self, available_width):
        # 20% 缩放用满 200 像素，40% 保持原有 312 像素。大窗让输入区多分空间。
        width = min(available_width, round(200 + (self.pet.width() - 200) * 0.56))
        if width == self._layout_width:
            return
        self._layout_width = width
        step = (width - 312) / 112
        text_size = max(12, round(13 + step * 1.5))
        style = _BAR_STYLE % dict(input=text_size + 1, button=text_size, minor=text_size - 1)
        self.composer.setStyleSheet(style)
        self.actions.setStyleSheet(style)
        self.top.setFixedSize(width, round(64 + step * 7))
        self.bottom.setFixedSize(width, round(36 + step * 5))
        self.input.setFixedHeight(round(28 + step * 3))
        self.send.setFixedSize(round(56 + step * 9), self.input.height())

    def show(self, *, full):
        if self.pet._status_visible:
            self.pet.toggle_status_bar(False)
        private = getattr(self.pet, "private_mode", False)
        self.reposition()
        self.bottom.setVisible(full)
        self.top.setVisible(not private)
        self._align_bubble()
        target = self.bottom if private else self.top
        target.raise_()
        target.activateWindow()
        if not private:
            self.input.setFocus()
        QApplication.instance().installEventFilter(self)

    def hide(self):
        QApplication.instance().removeEventFilter(self)
        if self.menu is not None:
            self.menu.close()
        if self.mic.isDown():
            self.mic.setDown(False)
            self.pet.stop_requested.emit()
        if self.pet._status_visible:
            self.pet.toggle_status_bar(False)
        self.bottom.hide()
        self.top.hide()
        self._align_bubble()

    def eventFilter(self, obj, event):
        kind = event.type()
        if self.pet._status_visible:
            if (kind == QEvent.Type.ApplicationDeactivate
                    or (kind == QEvent.Type.Close and obj is self.pet._status_bar)
                    or (kind == QEvent.Type.MouseButtonPress and isinstance(obj, QWidget)
                        and obj.window() is not self.pet._status_bar)):
                self.hide()
            elif kind == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
                self.hide()
                return True
            return False
        if kind == QEvent.Type.ApplicationDeactivate or (
                kind == QEvent.Type.Close and obj in (self.top, self.bottom)):
            self.hide()
        elif isinstance(obj, QWidget):
            if kind == QEvent.Type.MouseButtonPress:
                if obj.window() not in (self.pet, self.top, self.bottom) and not isinstance(obj.window(), QMenu):
                    self.hide()
            elif (kind == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape
                  and obj.window() in (self.pet, self.top, self.bottom)
                  and QApplication.activePopupWidget() is None):
                self.hide()
                return True
        return False

    def reposition(self):
        pet = self.pet
        if pet._status_visible:
            pet._position_status_bar()
            return
        frame = pet.frameGeometry()
        screen = QGuiApplication.screenAt(frame.center()) or pet.screen()
        bounds = screen.availableGeometry().adjusted(4, 4, -4, -4)
        self._fit_bars(bounds.width())
        # 复用穿透遮罩，不为打开菜单抓取 WebGL 帧，也不追随逐帧抖动。
        region = getattr(pet, "_body_region", None)
        body = region.boundingRect().translated(frame.topLeft()) if region and not region.isEmpty() else frame
        x = max(bounds.left(), min(frame.center().x() - self.top.width() // 2,
                                   bounds.right() - self.top.width() + 1))
        # 点击热区向外扩过几圈。布局时去掉其中的空白，留一圈容纳采样误差。
        inset = (pet.MASK_EXPAND_STEPS - 1) * pet.MASK_DOWN
        if region is not None and body.height() > inset * 2:
            body.adjust(0, inset, 0, -inset)
        head = frame.top() if pet._bubble_text else body.top()
        top = max(bounds.top(), min(head - self.top.height() - 9,
                                    bounds.bottom() - self.top.height() - self.bottom.height() - 6))
        bottom = min(bounds.bottom() - self.bottom.height() + 1,
                     max(body.bottom() + 10, top + self.top.height() + 6))

        def beside(y, height):
            # 紧贴屏幕边缘时优先向空的一侧让位，避免压住脸或脚。
            if region is not None and y <= body.bottom() and y + height > body.top():
                for edge in (frame.right() + 7, frame.left() - self.top.width() - 6,
                             body.right() + 7, body.left() - self.top.width() - 6):
                    if bounds.left() <= edge <= bounds.right() - self.top.width() + 1:
                        return edge
            return x

        self.top.move(beside(top, self.top.height()), top)
        self.bottom.move(beside(bottom, self.bottom.height()), bottom)
        self._align_bubble()

    def _align_bubble(self):
        if self.pet._bubble_text and self.pet._bubble_label.y() != self.bubble_y():
            self.pet._place_bubble()

    def bubble_y(self):
        if self.top.isHidden() or not self.top.geometry().intersects(self.pet.frameGeometry()):
            return 10
        return max(10, self.top.frameGeometry().bottom() - self.pet.y() + 7)

    def _run(self, callback, *args):
        self.hide()
        callback(*args)

    def _panel(self):
        self.hide()
        self.pet.toggle_status_bar(True)
        QApplication.instance().installEventFilter(self)

    def _popup(self, button, populate):
        if self.menu is not None:
            self.menu.close()
        menu = self.menu = QMenu(self.bottom)
        populate(menu)
        ui_style.style_menu(menu)
        menu.aboutToHide.connect(self._clear_menu)
        point = button.mapToGlobal(QPoint(0, button.height() + 6))
        bounds = button.screen().availableGeometry()
        if point.y() + menu.sizeHint().height() > bounds.bottom():
            point.setY(self.bottom.y() - menu.sizeHint().height() - 3)
        menu.popup(point)

    def _clear_menu(self):
        menu, self.menu = self.menu, None
        menu.deleteLater()

    def _action(self, menu, title, callback, *args):
        action = menu.addAction(title.replace("&", "&&"))
        action.triggered.connect(lambda _=False: self._run(callback, *args))
        return action

    def _foods(self, menu):
        pet = self.pet
        store = pet.food_store
        groups = store.grouped() if store and store.items else []
        if not groups:
            self._action(menu, "吃点东西", pet._on_eat_menu)
            return
        for label, items in groups:
            group = menu.addMenu(label) if len(groups) > 1 else menu
            for item in items:
                self._action(group, food_label(item), pet._on_feed_picked, item)

    def _play(self, menu):
        pet = self.pet
        try:
            checked = getattr(pet, "checkin_status_fn", lambda: False)()
            title = "今日已签到" if checked else "每日签到"
        except Exception:
            log.warning("签到状态不可用", exc_info=True)
            checked, title = True, "暂时无法签到"
        self._action(menu, title, pet.checkin_requested.emit).setEnabled(not checked)
        menu.addSeparator()
        for game_id, label in PET_GAMES:
            self._action(menu, label, pet.game_requested.emit, game_id)

    def _appearance(self, menu):
        pet, renderer = self.pet, self.pet.renderer
        if renderer:
            emotions = renderer.get_emotion_options()
            if emotions:
                sub = menu.addMenu("表情")
                for key, label in emotions:
                    self._action(sub, label, pet.play_emotion, key)
            active = getattr(renderer, "get_active_items", lambda: set())()
            selections = getattr(renderer, "get_appearance_selection", lambda: {})()
            for group in renderer.get_menu_groups():
                if group.get("kind") in {"emotion", "action"} or not group.get("items"):
                    continue
                sub = menu.addMenu(group["label"])
                select = getattr(pet, "appearance_selected", renderer.activate_menu_item)
                for key, label in group["items"]:
                    action = self._action(sub, label, select, group["id"], key)
                    action.setCheckable(True)
                    action.setChecked(key in active or selections.get(group["id"]) == key)
        if menu.isEmpty():
            menu.addAction("当前模型没有可选装扮").setEnabled(False)
        menu.addSeparator()
        self._action(menu, "模型设置", pet.open_settings_requested.emit)

    def _system(self, menu):
        pet = self.pet
        self._action(menu, "提醒与消息", pet.inbox_requested.emit)
        self._action(menu, "打开控制台", pet.open_settings_requested.emit)
        menu.addSeparator()
        self._action(menu, "隐藏桌宠", pet.hide)
        self._action(menu, "退出", pet.quit_requested.emit)
