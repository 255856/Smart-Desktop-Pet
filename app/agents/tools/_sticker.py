"""按已标注含义发送本地静图或动图；不联网、没有命中就不发送。"""

from __future__ import annotations

from contextlib import nullcontext
import logging
from pathlib import Path

from app.modules.chat.stickers import get_sticker, pick_sticker, sticker_marker
from app.modules.chat.sticker_policy import current_sticker_turn

from ._core import ToolRegistry
from ._decorator import tool

log = logging.getLogger(__name__)


def register(reg: ToolRegistry) -> None:
    @tool(
        description="按含义检索本地表情包并发送到聊天，支持静图/GIF。query 用中文描述，如抱抱、加油、晚安；没有匹配就不发。每轮最多一张。",
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "本轮要表达的含义或关键词"},
                "sticker_id": {"type": "string", "description": "索引中已知的精确 ID，可选"},
                "emotion": {"type": "string", "description": "兼容情绪别名，可选"},
            },
            "required": [],
        },
    )
    def send_sticker(query: str = "", sticker_id: str = "", emotion: str = "") -> str:
        turn = current_sticker_turn.get()
        if turn is not None and not turn.allowed:
            return "本轮不发送表情包，正常回复即可。"
        lock = turn.lock if turn is not None else nullcontext()
        with lock:
            if turn is not None and turn.sent:
                return "本轮已发送一张表情包，不重复发送。"
            sticker = (
                get_sticker(sticker_id)
                if sticker_id
                else pick_sticker(
                    query=query,
                    emotion=emotion,
                    exclude=turn.recent if turn and not turn.explicit else (),
                )
            )
            if sticker is None:
                if sticker_id:
                    return "错误：指定的表情包不存在或尚未标注，本次没有发送。"
                return "本地没有匹配的已标注表情包，本次不发送，继续正常回复。"
            if not Path(sticker.file).is_file():
                return "错误：表情包文件已不存在，本次没有发送。"
            if turn and not turn.explicit and sticker.id in turn.recent:
                return "最近已发送过这张表情包，本次不重复发送，继续正常回复。"
            if turn is not None:
                turn.sent = sticker.id
            return f"已发送表情包「{sticker.label}」。{sticker_marker(sticker.id)}"

    reg.register(send_sticker)
