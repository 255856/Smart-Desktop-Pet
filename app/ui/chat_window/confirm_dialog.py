"""危险工具确认弹窗：自定义 QDialog，避免 QMessageBox 在 frameless 父窗口下被 dismiss。"""
from __future__ import annotations

import logging

from app.core.qt.qt_compat import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    Qt, QSize, pyqtSlot,
)

log = logging.getLogger(__name__)


class _DangerConfirmDialog(QDialog):
    """危险工具确认弹窗：独立 top-level QDialog，拒绝 / 允许两个按钮。

    协议:
      - exec() 返回 int: 1 = 允许 (Accepted), 0 = 拒绝 (Rejected)
      - 超时（通过 _close_confirm_box 调 reject()）返回 0
      - WA_DeleteOnClose 防止内存泄漏
    """

    def __init__(self, name: str, args_pretty: str, parent=None):
        # parent=None 让 QDialog 完全独立，不继承 chat_window 的 flags
        super().__init__(parent)
        # 显式控制所有 window flags，不让 Qt 帮我们猜
        self.setWindowFlags(
            Qt.WindowType.Dialog
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowSystemMenuHint
            | Qt.WindowType.WindowTitleHint
        )
        # 关掉后自动释放
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        # ApplicationModal 阻塞整个 app 的输入直到用户点按钮
        self.setWindowModality(Qt.WindowModality.ApplicationModal)
        # 工具名 + 参数展示
        self._name = name
        self._args_pretty = args_pretty or "  (无)"

        # 中文标签
        from app.ui.chat_window.utils import _DANGEROUS_LABELS
        label = _DANGEROUS_LABELS.get(name, name)
        memory = name == "remember_fact"
        self.setWindowTitle("确认保存记忆" if memory else "危险工具确认")
        self.setMinimumSize(QSize(420, 200))

        # --- 布局:标题 + 参数,下方拒绝 / 允许按钮 ---
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(12)

        # 标题行(粗体红字)
        title = QLabel("要将这些个人信息保存到长期记忆吗？" if memory else f"桌宠想要调用危险工具：{label}")
        title.setStyleSheet(
            "font-size:13pt; font-weight:600; color:@danger;"
            "padding-bottom:4px;"
        )
        layout.addWidget(title)

        # 参数(纯文本 monospace)
        body = QLabel(
            "参数：\n"
            f"{self._args_pretty}\n\n"
            "是否允许？（默认拒绝 —— 不点「允许执行」就不会执行）"
        )
        body.setTextFormat(Qt.TextFormat.PlainText)
        body.setStyleSheet(
            "color:@text; font-size:10.5pt; line-height:1.55;"
            "background:@surface-sunken; border:1px solid @line; border-radius:6px;"
            "padding:10px 12px;"
        )
        body.setWordWrap(True)
        body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(body, 1)

        # 按钮
        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_row.addStretch(1)

        self._no_btn = QPushButton("拒绝（默认）")
        self._no_btn.setMinimumWidth(120)
        self._no_btn.setMinimumHeight(34)
        self._no_btn.setStyleSheet(
            "QPushButton{background:@surface-sunken;color:@text;border:none;border-radius:6px;}"
            "QPushButton:hover{background:@surface-hover;}"
            "QPushButton:pressed{background:@line;}"
        )
        self._no_btn.clicked.connect(self._on_no)
        # Tab order 第一（No 是默认，跟 QMessageBox 一致）
        btn_row.addWidget(self._no_btn)

        self._yes_btn = QPushButton("保存记忆" if memory else "允许执行")
        self._yes_btn.setMinimumWidth(120)
        self._yes_btn.setMinimumHeight(34)
        self._yes_btn.setStyleSheet(
            "QPushButton{background:@danger;color:@bg;border:none;border-radius:6px;font-weight:600;}"
            "QPushButton:hover{background:@danger-d;}"
            "QPushButton:pressed{background:@danger-d;}"
        )
        self._yes_btn.clicked.connect(self._on_yes)
        btn_row.addWidget(self._yes_btn)

        layout.addLayout(btn_row)
        # 默认焦点在 No 上（防误点）
        self._no_btn.setDefault(True)
        self._no_btn.setAutoDefault(True)
        # 桌面输入、语音唤醒都可能在用户打字时弹窗，回车不能直接授权。
        self._no_btn.setShortcut("Esc")
        self._yes_btn.setAutoDefault(False)
        self._no_btn.setFocus()

    @pyqtSlot()
    def _on_yes(self):
        log.info("danger confirm: user pressed YES for tool=%r", self._name)
        self.accept()

    @pyqtSlot()
    def _on_no(self):
        log.info("danger confirm: user pressed NO for tool=%r", self._name)
        self.reject()

    def reject(self) -> None:
        """让超时路径 _close_confirm_box 也能干净关掉，统一走 Rejected(0)。"""
        log.info("danger confirm: rejected (timeout or close) for tool=%r", self._name)
        super().reject()


__all__ = ["_DangerConfirmDialog"]
