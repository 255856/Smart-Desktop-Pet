"""桌面、网页和后台任务共享的请求上下文及事件。"""
from __future__ import annotations

import asyncio
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Literal, TYPE_CHECKING

from app.modules.pet.feedback import StateSnapshot
from app.infra.desktop_plan import DesktopTaskAuthorization

if TYPE_CHECKING:
    from app.agents.runtime.request_budget import RequestBudget


@dataclass(frozen=True)
class RunContext:
    run_id: str
    root_run_id: str
    thread_id: str
    budget: RequestBudget
    origin: str = "user"
    parent_run_id: str | None = None
    snapshot: StateSnapshot | None = None
    # 只在同一轮聊天内有效。保存发件账户和回复对象的核对结果，不保存邮件正文。
    mail_targets: dict = field(default_factory=dict, repr=False, compare=False)
    # 仅在本轮阻止对已检查且无输入框的窗口盲填。无正文、无授权，不能跨轮继承。
    desktop_no_edits: set = field(default_factory=set, repr=False, compare=False)
    desktop_submitted: set = field(default_factory=set, repr=False, compare=False)
    recycle_attempts: set = field(default_factory=set, repr=False, compare=False)
    desktop_searches: set = field(default_factory=set, repr=False, compare=False)
    desktop_task_authorization: DesktopTaskAuthorization = field(
        default_factory=DesktopTaskAuthorization, repr=False, compare=False)
    desktop_lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False, compare=False)
    desktop_replans: dict = field(default_factory=dict, repr=False, compare=False)
    desktop_uncertain: set = field(default_factory=set, repr=False, compare=False)

    @property
    def interactive(self):
        return self.origin == "user" and not self.parent_run_id

    def mail_target(self, args):
        key = (args.get("sender"), args.get("recipient"), args.get("reply_id") or "")
        if not all(isinstance(value, str) for value in key):
            return None
        target = self.mail_targets.get(key)
        if target and (not key[2] or target["subject"] == args.get("subject")):
            return target
        return None


@dataclass(frozen=True)
class AgentEvent:
    kind: Literal["text", "reasoning", "tool", "confirmation", "meta", "error", "completed"]
    run_id: str
    payload: dict[str, Any] = field(default_factory=dict)


current_run_context: ContextVar[RunContext | None] = ContextVar("run_context", default=None)
current_event_sink: ContextVar[Any] = ContextVar("run_event_sink", default=None)
current_tool_grant: ContextVar[tuple | None] = ContextVar("tool_grant", default=None)
current_recycle_target = ContextVar("recycle_target", default=None)
current_script = ContextVar("script_review", default=None)


def args_digest(args) -> str:
    import hashlib
    import json
    return hashlib.sha256(json.dumps(args, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()
