"""桌宠统一异常类型。

LLMError 原本在 app/agents/llm/llm_client.py，被 chat_window / worker / dashboard / tests
多处 import。「LLM 调用错误」是跨层概念（UI 层 catch、agent 层 throw），不属于
某个 LLM 实现细节。收到 app.core.errors 后：
  UI 层不需要 import 整个 llm_client；
  后续 MCP / 工具错误可一并放这里，统一约定；
  `from app.agents.llm.llm_client import LLMError` 仍兼容（向后兼容 re-export）。
"""
from __future__ import annotations


class LLMError(RuntimeError):
    """大模型调用异常（HTTP 非 2xx / 流中断 / 超时 / 解析失败等）。"""


# 主人在聊天窗里看到的网络异常兜底文案。
#
# 之前的实现直接把 httpx 异常 text（`RemoteProtocolError('Server disconnected...')`）
# 渲染给主人，stack trace 露出来 = 主人看到内部细节 = 体验崩溃 + 完全没意义。
#
# 现在 catch 端把网络异常统一改写成这一句，LLMError 的 message 里带它，
# 上层 chat_window / dashboard 直接显示。
USER_FRIENDLY_NETWORK_ERROR = "主人连接超时啦，稍等再试试~"


def friendly_network_error(exc: BaseException | None = None) -> LLMError:
    """网络异常 → LLMError，message 是给主人看的（不带 stack / 库名）。"""


__all__ = ["LLMError", "USER_FRIENDLY_NETWORK_ERROR", "friendly_network_error"]