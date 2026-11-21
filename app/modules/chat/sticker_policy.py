"""模型自主选择表情包；只限制每轮数量与近期重复，不额外调用模型。"""

from collections import OrderedDict
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
import re
import threading


@dataclass
class StickerTurn:
    allowed: bool
    explicit: bool = False
    sent: str = ""
    recent: tuple = ()
    previous_sent: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock)


current_sticker_turn = ContextVar("sticker_turn", default=None)
_history = OrderedDict()
_lock = threading.Lock()


@contextmanager
def sticker_turn(thread_id, text, *, user=True):
    explicit = isinstance(text, str) and bool(
        re.search(r"(?:发|来|给|要).{0,12}(?:表情包|动图|GIF)", text, re.I)
    )
    with _lock:
        previous, recent = _history.get(thread_id, (False, ()))
    turn = StickerTurn(bool(user), explicit, recent=recent, previous_sent=previous)
    token = current_sticker_turn.set(turn)
    try:
        yield turn
    finally:
        current_sticker_turn.reset(token)
        if user:
            with _lock:
                _history[thread_id] = (
                    bool(turn.sent),
                    (*recent[-3:], turn.sent) if turn.sent else recent,
                )
                _history.move_to_end(thread_id)
                while len(_history) > 128:
                    _history.popitem(last=False)


def instruction():
    turn = current_sticker_turn.get()
    if turn is None or not turn.allowed or turn.sent:
        return ""
    return (
        "是否发送表情包完全由你根据语境决定，不需要每轮发送：用 send_sticker 的 query 描述当前情绪或含义，"
        "支持静图和 GIF。根据对话决定是否需要，未命中就不发；不要猜图片 ID。"
        "最多一张，不要影响正常文字回复。"
        + (
            "上一轮已经发送过，优先用文字回应，避免刷屏。"
            if turn.previous_sent and not turn.explicit
            else ""
        )
        + ("" if turn.explicit else "检索未命中时不要额外向用户解释。")
    )
