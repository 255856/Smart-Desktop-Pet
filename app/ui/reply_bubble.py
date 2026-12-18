"""桌面只显示回复正文。历史和附件仍由聊天窗口管理。"""
import re
import time

from app.core.qt.qt_compat import QApplication, QLabel, QMenu, Qt, QTimer, event_global_pos

_CODE = re.compile(r"~~~.*?(?:~~~|\Z)|\x60{3}.*?(?:\x60{3}|\Z)", re.S)
_LINK = re.compile(r"(!?)\[[^\]\n]{0,256}\]\([^)\n]*(?:\)|\Z)")
_URL = re.compile(r"(?:https?|file)://[^\s，。！？]+")


def pages(text, limit):
    text = _CODE.sub("［代码 · 点击查看］", text)
    text = _LINK.sub(lambda m: "［图片］" if m[1] else "［链接或附件］", text)
    text = " ".join(_URL.sub("［链接］", text).split())
    start = 0
    out = []
    while start < len(text):
        end = min(start + limit, len(text))
        if end < len(text):
            split = max(text.rfind(mark, start + limit // 2, end) for mark in "。！？；，.!? ")
            if split >= 0:
                end = split + 1
        out.append(text[start:end].strip())
        start = end
    return out or [""]


class ReplyBubble(QLabel):
    def __init__(self, pet):
        super().__init__(pet)
        self.pet = pet
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.flush = QTimer(self)
        self.flush.setSingleShot(True)
        self.flush.timeout.connect(self.render)
        self.reset()

    def reset(self):
        self.flush.stop()
        self.reply = ""
        self.pinned = False
        self.index = None
        self.parts = []
        self.setToolTip("")
        self.unsetCursor()

    def update_reply(self, text):
        initial = not self.reply
        self.reply = text
        if initial:
            self.setToolTip("点击查看全文，滚轮翻页，右键复制或固定")
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            self.render()
        elif not self.flush.isActive():
            self.flush.start(55)

    def render(self):
        self.flush.stop()
        if not self.reply:
            return
        limit = min(84, max(16, (self.pet.width() - 50) // 12 * 3))
        self.parts = pages(self.reply, limit)
        self.browse(0)

    def browse(self, delta):
        if not self.parts:
            return
        last = len(self.parts) - 1
        page = max(0, min(last, (last if self.index is None else self.index) + delta))
        self.index = None if page == last else page
        display = self.parts[page]
        if last:
            display += f"\n{page + 1}/{last + 1}   查看全文 ↗"
        if display != self.pet._bubble_text or self.isHidden():
            self.pet._bubble_text = display
            self.setText(display)
            self.show()
            self.pet._place_bubble()

    def wheelEvent(self, event):
        if self.reply and event.angleDelta().y():
            self.browse(-1 if event.angleDelta().y() > 0 else 1)
            event.accept()
        else:
            super().wheelEvent(event)

    def leaveEvent(self, event):
        if self.reply:
            self.pet._bubble_until = max(self.pet._bubble_until, time.time() + 2)
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if not self.reply:
            return super().mousePressEvent(event)
        event.accept()
        if event.button() == Qt.MouseButton.LeftButton:
            self.pet.chat_requested.emit()
        elif event.button() == Qt.MouseButton.RightButton:
            menu = QMenu(self)
            copy = menu.addAction("复制完整回复")
            pin = menu.addAction("取消固定" if self.pinned else "固定到下次对话")
            was_pinned = self.pinned
            self.pinned = True
            selected = menu.exec(event_global_pos(event))
            self.pinned = not was_pinned if selected == pin else was_pinned
            if selected == copy and self.reply:
                QApplication.clipboard().setText(self.reply)
            self.pet._bubble_until = max(self.pet._bubble_until, time.time() + 2)
            menu.deleteLater()
