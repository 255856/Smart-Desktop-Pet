"""危险工具确认弹窗：自定义 QDialog，避免 QMessageBox 在 frameless 父窗口下被 dismiss。"""
from __future__ import annotations

import logging

from app.core.qt.qt_compat import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    Qt, QSize, pyqtSlot, QPlainTextEdit, QApplication,
)

log = logging.getLogger(__name__)


def confirmation_text(name, args):
    if name == "recycle_file":
        from app.agents.runtime.events import current_run_context, current_recycle_target
        target = current_recycle_target.get()
        if not current_run_context.get() or not target:
            raise ValueError("文件未核对")
        return target.review()
    if name == "run_script":
        from app.agents.runtime.events import current_script
        path = args.get("script_path", "")
        script = current_script.get()
        preview = script.preview() if script else "无法读取预览，请先在本机核对脚本。"
        return (f"脚本　{path}\n参数　{args.get('args', '')}\n"
                "脚本会使用当前用户的权限，可能修改或永久删除文件。\n\n脚本内容\n" + preview)
    if name == "send_email":
        from app.agents.runtime.events import current_run_context
        ctx = current_run_context.get()
        target = (ctx.mail_target(args) if ctx else None) or {}
        lines = [f"发件人　{args.get('sender', '')}", f"收件人　{args.get('recipient', '')}"]
        if args.get("reply_id"):
            lines.extend([f"回复原信　{target.get('from', '')}　{target.get('date', '')}",
                          f"原信编号　{args['reply_id']}"])
        lines.extend([f"主题　{args.get('subject', '')}", "", "正文", str(args.get("body", ""))])
        return "\n".join(lines)
    if name == "desktop_control":
        from app.infra.desktop_plan import confirmation, current_plan
        plan = current_plan.get()
        if not plan:
            raise ValueError("未绑定本次桌面操作窗口")
        if args["steps"][0]["action"] == "draft":
            return plan.review
        if args["steps"][0]["action"] == "vision":
            from app.infra.desktop_plan import VisionPrompt
            step = args["steps"][0]
            w = plan.scope[step["window"]]
            ep = plan.vision
            kind = "本机地址" if ep.local else "外部服务"
            return VisionPrompt(
                f"窗口　{w.title}（{w.exe}，进程 {w.pid}）\n查找　{step['target']}\n"
                f"识图模型　{ep.model}\n{kind}　{ep.url}\n\n"
                "将把此窗口整个客户区的一张图片和查找目标交给上述服务。画面可能包含聊天记录或其他隐私。"
                "桌宠不保存图片，定位描述会返回聊天模型。请先隐藏无关信息。不会执行点击或填写。")
        from app.infra.desktop_plan import DesktopTaskPrompt, task_authorizable
        text = confirmation(args["steps"], plan.scope, plan.task_goal, music=plan.music)
        return DesktopTaskPrompt(text) if task_authorizable(args["steps"]) else text
    if name == "click_mouse":
        return (f"左键点击 {args.get('count', 1)} 次，间隔 {args.get('interval_ms', 500)} 毫秒。\n\n"
                "允许后 15 秒内切换到目标窗口，鼠标移到目标上，按 F8 开始。\n"
                "按 Esc、移开鼠标或切换窗口即可停止。\n\n"
                "目标内容可能变化，请避开支付、删除、提交和授权按钮。")
    return "\n".join(f"  {k}: {v}" for k, v in (args or {}).items())


class MessageDialog(QDialog):
    """接收冻结的窗口及会话信息。模型不能用正文或标题更改按钮的语义。"""

    def __init__(self, review, parent=None):
        super().__init__(parent)
        self.choice = None
        self.review = review
        self.setWindowTitle("核对消息" if review.can_send else "消息草稿")
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.WindowStaysOnTopHint |
                            Qt.WindowType.WindowTitleHint | Qt.WindowType.WindowSystemMenuHint)
        self.setWindowModality(Qt.WindowModality.ApplicationModal)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.resize(560, 490 if review.state else 440)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 18)
        layout.setSpacing(12)
        if review.state:
            details = QPlainTextEdit()
            details.setPlainText(review.details())
            details.setReadOnly(True)
            details.setMinimumHeight(5 * details.fontMetrics().lineSpacing() + 16)
            layout.addWidget(details, 2)
        else:
            details = QLabel(review.details())
            details.setTextFormat(Qt.TextFormat.PlainText)
            details.setWordWrap(True)
            details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            layout.addWidget(details)
            tip = QLabel(review.handoff())
            tip.setWordWrap(True)
            layout.addWidget(tip)
        label = QLabel("消息正文（可修改）")
        label.setStyleSheet("font-weight: 600;")
        layout.addWidget(label)
        self.editor = QPlainTextEdit()
        self.editor.setAccessibleName("消息正文")
        self.editor.setStyleSheet(
            "QPlainTextEdit{padding:8px; background:@input-bg; color:@text; border:1px solid @border; border-radius:6px;}"
            "QPlainTextEdit:focus{border-color:@accent;}")
        self.editor.setPlainText(review.body)
        layout.addWidget(self.editor, 3)
        self.note = QLabel("复制会替换剪贴板内容，不会填写或发送消息。")
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        row = QHBoxLayout()
        layout.addLayout(row)
        cancel = QPushButton("取消")
        cancel.setMinimumSize(84, 36)
        cancel.setDefault(True)
        cancel.clicked.connect(self.reject)
        row.addWidget(cancel)
        row.addStretch(1)
        self.copy_btn = QPushButton("仅复制正文")
        self.copy_btn.setMinimumSize(120, 36)
        self.copy_btn.setAutoDefault(False)
        self.copy_btn.clicked.connect(lambda: self.choose("copy"))
        row.addWidget(self.copy_btn)
        if review.can_send:
            self.send_btn = QPushButton("确认发送一次")
            self.send_btn.setMinimumSize(132, 36)
            self.send_btn.setStyleSheet(
                "QPushButton{background:@danger; color:@bg; border:none; border-radius:6px;}"
                "QPushButton:hover{background:@danger-d;}")
            self.send_btn.setAutoDefault(False)
            self.send_btn.clicked.connect(lambda: self.choose("send"))
            row.addWidget(self.send_btn)
        cancel.setFocus()

    def choose(self, action):
        import time
        from app.infra.desktop_message import MessageChoice
        from app.infra.desktop_plan import Stop, validate
        if self.choice or time.monotonic() >= self.review.expires:
            self.reject()
            return
        text = self.editor.toPlainText()
        if not text.strip():
            self.note.setText("请先填写正文。")
            return
        if action == "copy":
            clipboard = QApplication.clipboard()
            clipboard.setText(text)
            if clipboard.text() != text:
                self.note.setText("无法核实剪贴板内容，请手动复制。")
                return
        elif action == "send" and self.review.can_send:
            try:
                validate([dict(window=self.review.window.title, action="draft", target=self.review.target, text=text)])
            except Stop as exc:
                self.note.setText(str(exc))
                return
        else:
            return
        self.choice = MessageChoice(action, text)
        self.accept()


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
        self.choice = False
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
        titles = {"desktop_control": "确认桌面操作", "send_email": "确认发送邮件", "click_mouse": "确认定点点击", "remember_fact": "确认保存记忆"}
        self.setWindowTitle(titles.get(name, "危险工具确认"))
        self.setMinimumSize(QSize(420, 200))

        # --- 布局:标题 + 参数,下方拒绝 / 允许按钮 ---
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(12)

        # 标题行(粗体红字)
        title = QLabel({"desktop_control": "允许按这些步骤操作指定窗口吗？", "send_email": "核对收件地址和正文后发送", "click_mouse": "允许桌宠在指定位置点击吗？"}.get(
            name, "要将这些个人信息保存到长期记忆吗？" if memory else f"桌宠想要调用危险工具：{label}"))
        title.setStyleSheet(
            "font-size:13pt; font-weight:600; color:@danger;"
            "padding-bottom:4px;"
        )
        layout.addWidget(title)

        if name in {"send_email", "desktop_control", "recycle_file", "run_script"}:
            self.resize(560, 480)
            body = QPlainTextEdit()
            body.setReadOnly(True)
            body.setPlainText(self._args_pretty)
        else:
            body = QLabel(self._args_pretty if name == "click_mouse" else
                          "参数：\n" + self._args_pretty + "\n\n是否允许？（默认拒绝）")
            body.setTextFormat(Qt.TextFormat.PlainText)
            body.setWordWrap(True)
            body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        body.setStyleSheet(
            "color:@text; font-size:10.5pt; line-height:1.55;"
            "background:@surface-sunken; border:1px solid @line; border-radius:6px;"
            "padding:10px 12px;"
        )
        layout.addWidget(body, 1)
        if name == "recycle_file":
            self.setWindowTitle("核对文件")
            title.setText("将这个文件移入回收站吗？")
        from app.infra.desktop_plan import DesktopTaskPrompt
        if name == "desktop_control" and isinstance(args_pretty, DesktopTaskPrompt):
            title.setText("允许桌宠完成这次桌面任务吗？")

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

        yes_label = "允许本次任务" if name == "desktop_control" and isinstance(args_pretty, DesktopTaskPrompt) else "允许执行"
        self._yes_btn = QPushButton({"send_email": "发送邮件", "click_mouse": "允许，等待 F8",
                                     "recycle_file": "移入回收站", "remember_fact": "保存记忆"}.get(name, yes_label))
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
        from app.infra.desktop_plan import VisionPrompt
        if isinstance(args_pretty, VisionPrompt):
            title.setText("允许将这个窗口的画面交给识图模型吗？")
            self._yes_btn.setText("同意提交这张窗口图片")
            self.setWindowTitle("单次视觉识别")
        self._no_btn.setFocus()

    @pyqtSlot()
    def _on_yes(self):
        from app.infra.desktop_plan import DesktopTaskChoice, DesktopTaskPrompt, VisionChoice, VisionPrompt
        if isinstance(self._args_pretty, VisionPrompt):
            self.choice = VisionChoice()
        elif isinstance(self._args_pretty, DesktopTaskPrompt):
            self.choice = DesktopTaskChoice()
        else:
            self.choice = True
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
