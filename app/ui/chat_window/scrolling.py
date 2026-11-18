"""聊天滚动状态与输入区上方的最新消息入口。"""
from app.core.qt.qt_compat import QObject, QEvent, QToolButton, Qt


class LatestMessageButton(QObject):
    def __init__(self, view):
        super().__init__(view)
        self.view = view
        self.button = QToolButton(view.viewport())
        self.button.setText("↓")
        self.button.setObjectName("latest_message_button")
        self.button.setAccessibleName("回到最新消息")
        self.button.setToolTip("回到最新消息")
        self.button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.button.setFixedSize(36, 36)
        self.button.setStyleSheet(
            "QToolButton{background:palette(base);color:palette(text);border:1px solid @border;"
            "border-radius:18px;font-size:22px;}QToolButton:hover{background:@accent-bg;}")
        self.button.clicked.connect(self.jump)
        view.viewport().installEventFilter(self)
        bar = view.verticalScrollBar()
        bar.valueChanged.connect(self.update)
        bar.rangeChanged.connect(self.update)
        self.update()

    def eventFilter(self, obj, event):
        if event.type() in (QEvent.Type.Resize, QEvent.Type.Show):
            self.update()
        return False

    def update(self, *_):
        viewport = self.view.viewport()
        self.button.move(max(0, (viewport.width()-36)//2), max(0, viewport.height()-48))
        bar = self.view.verticalScrollBar()
        self.button.setVisible(bar.maximum()-bar.value() > 24)
        self.button.raise_()

    def jump(self):
        bar = self.view.verticalScrollBar()
        bar.setValue(bar.maximum())
