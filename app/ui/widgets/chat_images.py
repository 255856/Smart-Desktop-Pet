"""聊天图片预览与可见动图播放；隐藏和滚出视口后释放解码器。"""

from __future__ import annotations
import base64
from pathlib import Path
from app.core.qt.qt_compat import (
    QApplication,
    QBuffer,
    QByteArray,
    QDialog,
    QHBoxLayout,
    QLabel,
    QObject,
    QPixmap,
    QPushButton,
    QScrollArea,
    QSize,
    QTextCursor,
    QTextDocument,
    Qt,
    QTimer,
    QUrl,
    QVBoxLayout,
    QMovie,
)


class ImagePreview(QDialog):
    def __init__(self, source, parent=None):
        super().__init__(parent, Qt.WindowType.Window)
        self.setObjectName("image_preview")
        self.setWindowTitle("图片预览")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.movie = None
        self.buffer = None
        self.pixmap = QPixmap()
        if source.startswith("file:"):
            path = QUrl(source).toLocalFile()
            self.pixmap.load(path)
            if Path(path).suffix.lower() in (".gif", ".webp"):
                movie = QMovie(path, parent=self)
                if movie.isValid() and movie.frameCount() > 1:
                    self.movie = movie
                else:
                    movie.deleteLater()
        elif source.startswith("data:image/"):
            try:
                raw = base64.b64decode(source.split(",", 1)[1], validate=True)
                self.pixmap.loadFromData(raw)
                self.buffer = QBuffer(self)
                self.buffer.setData(QByteArray(raw))
                self.buffer.open(QBuffer.ReadOnly)
                movie = QMovie(self.buffer, QByteArray(), self)
                if movie.isValid() and movie.frameCount() > 1:
                    self.movie = movie
                else:
                    movie.deleteLater()
            except (ValueError, IndexError):
                pass
        self.valid = not self.pixmap.isNull()
        self.scale = 1.0
        layout = QVBoxLayout(self)
        toolbar = QHBoxLayout()
        for text, callback in [
            ("适应窗口", self.fit),
            ("原始大小", lambda: self.zoom(1)),
            ("放大", lambda: self.zoom(self.scale * 1.25)),
            ("缩小", lambda: self.zoom(self.scale / 1.25)),
        ]:
            button = QPushButton(text)
            button.clicked.connect(callback)
            toolbar.addWidget(button)
        layout.addLayout(toolbar)
        self.scroll = QScrollArea()
        self.label = QLabel()
        self.label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.scroll.setWidget(self.label)
        layout.addWidget(self.scroll)
        if self.movie:
            self.movie.frameChanged.connect(self._frame)
        screen = QApplication.primaryScreen().availableGeometry()
        self.resize(min(900, int(screen.width() * 0.8)), min(720, int(screen.height() * 0.8)))
        QTimer.singleShot(0, self.fit)

    def _frame(self):
        self.label.setPixmap(self.movie.currentPixmap())

    def fit(self):
        if self.valid:
            viewport = self.scroll.viewport().size()
            self.zoom(
                min(
                    1,
                    viewport.width() / self.pixmap.width(),
                    viewport.height() / self.pixmap.height(),
                )
            )

    def zoom(self, value):
        if not self.valid:
            return
        self.scale = max(0.05, min(8, value))
        size = self.pixmap.size() * self.scale
        self.label.resize(size)
        if self.movie:
            self.movie.setScaledSize(size)
            self.movie.start()
            self._frame()
        else:
            self.label.setPixmap(
                self.pixmap.scaled(
                    size,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )

    def closeEvent(self, event):
        if self.movie:
            self.movie.stop()
        super().closeEvent(event)


class ChatAnimations(QObject):
    """最多解码 3 张可见动图；资源记录有界，重建历史后重新登记。"""

    def __init__(self, browser):
        super().__init__(browser)
        self.browser = browser
        self.paths = {}
        self.posters = {}
        self.movies = {}
        self.timer = QTimer(self)
        self.timer.setInterval(200)
        self.timer.timeout.connect(self.sync)
        self.timer.start()
        self.signature = None

    def register(self, path):
        import hashlib

        resource = "sticker-animation:" + hashlib.sha256(str(path).encode()).hexdigest()[:20]
        if resource not in self.paths:
            if len(self.paths) >= 512:
                oldest = next(iter(self.paths))
                self.paths.pop(oldest)
                self.posters.pop(oldest, None)
                self._stop(oldest)
            self.paths[resource] = str(path)
            poster = QPixmap(str(path))
            if poster.isNull():
                self.paths.pop(resource)
                return ""
            image = (
                poster.scaled(
                    QSize(160, 160),
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
                .toImage()
            )
            self.posters[resource] = image
        movie = self.movies.get(resource)
        image = movie.currentImage() if movie else self.posters[resource]
        self.browser.document().addResource(QTextDocument.ImageResource, QUrl(resource), image)
        self.signature = None
        return resource

    def _stop(self, resource):
        movie = self.movies.pop(resource, None)
        if movie:
            movie.stop()
            movie.deleteLater()

    def sync(self):
        browser = self.browser
        doc = browser.document()
        signature = (
            browser.isVisible(),
            doc.revision(),
            browser.verticalScrollBar().value(),
            browser.viewport().size().width(),
            browser.viewport().size().height(),
        )
        if signature == self.signature:
            return
        self.signature = signature
        visible = {}
        if browser.isVisible():
            block = doc.begin()
            while block.isValid() and len(visible) < 3:
                it = block.begin()
                while not it.atEnd() and len(visible) < 3:
                    fragment = it.fragment()
                    if fragment.isValid() and fragment.charFormat().isImageFormat():
                        fmt = fragment.charFormat().toImageFormat()
                        name = fmt.name()
                        if name in self.paths:
                            cursor = QTextCursor(doc)
                            cursor.setPosition(fragment.position())
                            rect = browser.cursorRect(cursor)
                            if (
                                rect.top() < browser.viewport().height()
                                and rect.top() + fmt.height() > 0
                            ):
                                visible[name] = fragment.position()
                    it += 1
                block = block.next()
        for name in list(self.movies):
            if name not in visible:
                self._stop(name)
        for name, position in visible.items():
            if name not in self.movies:
                movie = QMovie(self.paths[name], parent=self)
                movie.setScaledSize(QSize(160, 160))
                if not movie.isValid():
                    movie.deleteLater()
                    continue

                def update(_frame, resource=name, current=movie):
                    doc.addResource(
                        QTextDocument.ImageResource, QUrl(resource), current.currentImage()
                    )
                    browser.viewport().update()

                movie.frameChanged.connect(update)
                self.movies[name] = movie
                movie.start()
        # addResource 不修改文档内容，避免每帧触发流式消息重建。
