"""只读会话历史与搜索。"""
from __future__ import annotations

from datetime import datetime
from html import escape

from app.core.qt.qt_compat import (
    QApplication, QDialog, QLabel, QLineEdit, QTextBrowser, QVBoxLayout,
)
from app.core.qt.ui_theme import current_token
from app.ui import ui_style


class ConversationHistory(QDialog):
    def __init__(self, chat):
        super().__init__(chat)
        self.chat = chat
        self.setWindowTitle("会话历史")
        self.resize(600, 520)
        self.setStyleSheet(ui_style.DIALOG_QSS + "QDialog{background:@card;}")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(16)
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索对话内容…")
        self.search.setAccessibleName("搜索会话历史")
        self.search.textChanged.connect(self._render)
        layout.addWidget(self.search)
        self.count = QLabel()
        layout.addWidget(self.count)
        self.content = QTextBrowser()
        self.content.setOpenExternalLinks(False)
        self.content.setOpenLinks(False)
        layout.addWidget(self.content, 1)
        self._messages = []

    def refresh(self):
        try:
            self._messages = self.chat.chat_store.all()
        except Exception as exc:
            self.content.setPlainText(f"读取历史失败：{exc}\n重新打开此窗口可重试。")
            return
        self._render()

    def _render(self):
        query = self.search.text().casefold()
        messages = [m for m in self._messages if query in m.content.casefold()]
        self.count.setText(f"共 {len(messages)} 条匹配，显示最近 300 条" if len(messages) > 300 else f"共 {len(messages)} 条")
        parts = []
        # 富文本 HTML 不认 @令牌（QSS 才解析），这里运行时取实色
        accent = current_token("accent", QApplication.instance())
        for item in messages[-300:]:
            role = "我" if item.role == "user" else (item.character_name or self.chat.char_cfg.name)
            content = escape(item.content).replace("\n", "<br>")
            timestamp = datetime.fromtimestamp(item.ts).strftime("%m-%d %H:%M")
            parts.append(f'<p style="color:{accent};font-weight:600">{escape(role)} · {timestamp}</p>'
                         f'<p>{content}</p><hr>')
        self.content.setHtml('<body style="font-size:11pt;line-height:1.7">'+
                             ("".join(parts) or "没有符合条件的对话。")+'</body>')
