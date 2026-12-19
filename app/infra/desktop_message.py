"""独立于普通桌面点击的消息确认。只有受信的应用接口才能提供可发送的快照。"""
from __future__ import annotations

from dataclasses import dataclass
import time
from typing import Protocol

from app.infra.desktop_plan import Stop, Window, is_wechat, key, validate


@dataclass(frozen=True)
class Conversation:
    account: str
    conversation_id: str
    recipient: str
    kind: str
    body: str = ""
    # 附件由适配器核对实际内容并提供不可变标识，模型不得传路径。
    attachments: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class Receipt:
    account: str
    conversation_id: str
    message_id: str
    body: str
    attachments: tuple[tuple[str, str], ...] = ()


class Messenger(Protocol):
    def read(self, window: Window) -> Conversation | None:
        """只读取已获准访问的应用状态。重名且不能区分、输入区无法核实则返回 None。"""

    def submit(self, window: Window, expected: Conversation, body: str) -> Receipt | None:
        """应用须在提交时原子核对窗口和完整快照，并只返回本次提交的回执。"""


class WeChatDesktop:
    """自绘客户端仅提供本地核对指引。聊天标题不作为账号或会话标识。"""

    def read(self, window):
        return None

    def submit(self, window, expected, body):
        raise Stop("微信未提供可核实的发送接口。")

    @staticmethod
    def handoff(target):
        if key(target) == "文件传输助手":
            return "请在微信右侧核对「文件传输助手」，再粘贴并手动发送。"
        return "请在微信核对联系人或群聊资料，再粘贴并手动发送。"


def adapter_for(window: Window) -> Messenger | None:
    if is_wechat(window):
        return WeChatDesktop()
    # 普通 UIA/OCR 不能证明账号、会话和回执，默认只提供本地草稿。
    return None


@dataclass(frozen=True)
class Review:
    window: Window
    target: str
    body: str
    requested: bool
    state: Conversation | None
    expires: float

    @property
    def can_send(self):
        return self.requested and self.state is not None

    def details(self):
        lines = [f"应用　{self.window.title}（{self.window.exe}，进程 {self.window.pid}）"]
        if self.state is None:
            lines.append(f"拟发给　{self.target}（未核实）")
        else:
            s = self.state
            lines += [f"发件账号　{s.account}", f"{s.kind}　{s.recipient}", f"会话标识　{s.conversation_id}"]
            lines += [f"附件　{name}（{identifier}）" for name, identifier in s.attachments] or ["附件　无"]
        return "\n".join(lines)

    def handoff(self):
        if is_wechat(self.window):
            return WeChatDesktop.handoff(self.target)
        return "请在应用中核对发件账号、收件人和附件，再粘贴并手动发送。"


@dataclass(frozen=True)
class MessageChoice:
    action: str
    body: str


def prepare_review(window, step):
    adapter = adapter_for(window)
    state = adapter.read(window) if adapter else None
    # 不把另一个会话的内容带入确认框。已有非空且不同的输入也不能覆盖。
    if state:
        fields = [state.account, state.conversation_id, state.recipient, state.kind,
                  *(item for pair in state.attachments for item in pair)]
        if (state.recipient != step["target"] or state.body not in ("", step["text"])
                or not all(v.strip() and v.isprintable() for v in fields)):
            state = None
    return Review(window, step["target"], step["text"], step.get("send", False), state,
                  time.monotonic() + 60), adapter


def deliver(review, adapter, choice, cancelled, same_window):
    """调用方已消费本轮唯一机会。返回值不会包含用户在本机编辑的正文。"""
    if choice.action == "copy":
        return "ok", "已复制草稿，未填写或发送。" + review.handoff(), "desktop_copied"
    if choice.action != "send" or not review.can_send or not adapter:
        raise Stop("未获得有效的单次发送确认。")
    validate([dict(window=review.window.title, action="draft", target=review.target, text=choice.body)])
    if review.state.body and review.state.body != choice.body:
        raise Stop("原输入内容与修改后的正文不同，未发送。")
    def check():
        if cancelled() or time.monotonic() >= review.expires or not same_window(review.window):
            raise Stop("确认已取消、超时或窗口改变，未发送。")
    check()
    if adapter.read(review.window) != review.state:
        raise Stop("账号、会话、正文或附件发生变化，未发送。")
    check()
    try:
        receipt = adapter.submit(review.window, review.state, choice.body)
        if (isinstance(receipt, Receipt) and receipt.message_id.strip()
                and receipt.account == review.state.account
                and receipt.conversation_id == review.state.conversation_id
                and receipt.body == choice.body and receipt.attachments == review.state.attachments):
            return "ok", "应用已回执，消息已发送。", "desktop_sent"
    except Exception:
        pass  # 提交可能已经发生，不能归为可重试的普通失败。
    return "unknown", "未取得匹配的发送回执，请在应用内核对，勿重发。", "desktop_unknown"
