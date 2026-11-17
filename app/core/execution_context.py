"""请求执行权限与取消状态；工具层和 Agent 共用，不引入模型或 Qt 依赖。"""
from contextvars import ContextVar
from typing import Callable


tools_execution_disabled: ContextVar[bool] = ContextVar("tools_execution_disabled", default=False)
current_request_cancel: ContextVar[Callable[[], bool] | None] = ContextVar(
    "agent_request_cancel", default=None)
