"""临时对话只调用模型适配器。无工具、会话数据库、追踪、记忆或语音。"""
import asyncio
import threading

from app.core.qt.qt_compat import (
    QDialog, QHBoxLayout, QLabel, QLineEdit, QPushButton, QTextBrowser, QVBoxLayout, Signal,
)


class TemporaryChat(QDialog):
    result = Signal(object, str, bool)

    def __init__(self, config):
        super().__init__()
        self.config = config
        self.setWindowTitle("临时对话")
        self.resize(450, 420)
        self.setStyleSheet("""
            QTextBrowser, QLineEdit { background: @input-bg; color: @text; padding: 8px;
                border: 1px solid @field-border; border-radius: 8px; }
            QLineEdit:focus { border-color: @accent; }
            QPushButton { color: @bg; background: @accent; border: none;
                border-radius: 8px; padding: 8px 16px; }
            QPushButton:disabled { background: @field-border; color: @sub; }
        """)
        self.history = []
        self.pending = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)
        notice = QLabel("关闭后清空本次对话。这里不读写历史和记忆，也不调用工具。"
                        "内容会发给当前模型，服务商可能留存。本机仍统计模型用量。")
        notice.setWordWrap(True)
        layout.addWidget(notice)
        self.view = QTextBrowser()
        layout.addWidget(self.view)
        self.status = QLabel()
        layout.addWidget(self.status)
        row = QHBoxLayout()
        self.entry = QLineEdit()
        self.entry.setMaxLength(2000)
        self.entry.setPlaceholderText("只在本次对话中使用")
        self.entry.returnPressed.connect(self.submit)
        row.addWidget(self.entry)
        self.send = QPushButton("发送")
        self.send.clicked.connect(self.submit)
        self.send.setAutoDefault(False)
        row.addWidget(self.send)
        layout.addLayout(row)
        self.result.connect(self.receive)

    def submit(self):
        text = self.entry.text().strip()
        if self.pending or not text:
            return
        self.pending = cancel = threading.Event()
        self.history.append({"role": "user", "content": text})
        self.entry.clear()
        self.entry.setReadOnly(True)
        self.send.setEnabled(False)
        self.status.setText("等待回复…")
        self.redraw()
        messages = list(self.history[-15:])

        async def generate():
            from app.agents.llm.provider import LangChainModelProvider
            async with LangChainModelProvider(self.config) as model:
                return await model.complete(messages, cancel_check=cancel.is_set)

        def worker():
            try:
                answer = asyncio.run(generate()).text
            except (Exception, asyncio.CancelledError):
                answer = ""
            if not cancel.is_set():
                self.result.emit(cancel, answer, bool(answer))

        threading.Thread(target=worker, name="temporary-reply", daemon=True).start()

    def redraw(self):
        self.view.setPlainText("\n\n".join(
            ("我\n" if item["role"] == "user" else "回复\n") + item["content"]
            for item in self.history))
        bar = self.view.verticalScrollBar()
        bar.setValue(bar.maximum())

    def receive(self, cancel, text, success):
        if cancel is not self.pending:
            return
        self.pending = None
        self.entry.setReadOnly(False)
        self.send.setEnabled(True)
        if success:
            self.history.append({"role": "assistant", "content": text})
            self.status.clear()
        else:
            failed = self.history.pop()
            self.status.setText("这次没有收到回复，请检查模型设置后重试。")
            if not self.entry.text():
                self.entry.setText(failed["content"])
        self.redraw()

    def hideEvent(self, event):
        if self.pending:
            self.pending.set()
            self.pending = None
        self.history.clear()
        self.entry.clear()
        self.view.clear()
        self.entry.setReadOnly(False)
        self.status.clear()
        self.send.setEnabled(True)
        super().hideEvent(event)
