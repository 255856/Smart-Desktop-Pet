"""请求执行权限与取消状态；工具层和 Agent 共用，不引入模型或 Qt 依赖。"""
from contextvars import ContextVar
from typing import Callable


tools_execution_disabled: ContextVar[bool] = ContextVar("tools_execution_disabled", default=False)
current_request_cancel: ContextVar[Callable[[], bool] | None] = ContextVar(
    "agent_request_cancel", default=None)
# 由可信项目图设置，限制本轮文件工具的目标；不持久化任何授权。
current_project_workspace: ContextVar[str | None] = ContextVar("project_workspace", default=None)
# 由确认中间件安装；浏览器网关的具体动作仍须走同一权限链。
current_browser_dispatch: ContextVar[Callable | None] = ContextVar("browser_dispatch", default=None)
PROJECT_PATH_ARGUMENTS = {"create_file": "path", "edit_file": "path", "multi_edit": "path",
                          "read_text_file": "path", "read_file": "path", "run_script": "script_path"}
