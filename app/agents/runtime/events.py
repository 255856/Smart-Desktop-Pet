"""桌面、网页和后台任务共享的请求上下文及事件。"""
from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Literal, TYPE_CHECKING

from app.modules.pet.feedback import StateSnapshot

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


@dataclass(frozen=True)
class AgentEvent:
    kind: Literal["text", "reasoning", "tool", "confirmation", "meta", "error", "completed"]
    run_id: str
    payload: dict[str, Any] = field(default_factory=dict)


current_run_context: ContextVar[RunContext | None] = ContextVar("run_context", default=None)
current_event_sink: ContextVar[Any] = ContextVar("run_event_sink", default=None)
current_tool_grant: ContextVar[tuple | None] = ContextVar("tool_grant", default=None)


def args_digest(args) -> str:
    import hashlib
    import json
    return hashlib.sha256(json.dumps(args, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()
