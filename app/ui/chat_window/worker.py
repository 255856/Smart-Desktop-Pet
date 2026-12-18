"""chat_window QThread worker：把 async 流式调用包装到 QThread 里跑。"""
from __future__ import annotations

import logging
import threading

import httpx

from app.core.qt.qt_compat import QThread, Signal
from app.core.errors import USER_FRIENDLY_NETWORK_ERROR

log = logging.getLogger(__name__)


# httpx 网络异常族（连接断 / 超时 / DNS 失败 / 远程协议错）
_NETWORK_EXC = (
    httpx.RemoteProtocolError,
    httpx.ConnectError,
    httpx.ConnectTimeout,
    httpx.ReadTimeout,
    httpx.WriteTimeout,
    httpx.PoolTimeout,
    httpx.NetworkError,
    ConnectionError,
)


def _failure_message(exc: BaseException) -> str:
    """worker 抛异常时给主人看的文案（网络异常统一转友好文案）。"""
    if isinstance(exc, _NETWORK_EXC):
        log.warning("worker 网络异常转友好文案：%r", exc)
        return USER_FRIENDLY_NETWORK_ERROR
    return repr(exc)


from app.modules.chat.runtime_service import ChatRuntimeService


_imports_lock = threading.Lock()
_imports_started = False


def prepare_chat_imports() -> None:
    """首次输入时在后台导入聊天依赖，不创建客户端、读取对话或联网。"""
    global _imports_started
    with _imports_lock:
        if _imports_started:
            return
        _imports_started = True

    def load():
        global _imports_started
        try:
            from app.agents.runtime.langchain_agent import LangChainAgent  # noqa: F401
            from langchain.agents import create_agent  # noqa: F401
            from langchain_openai import ChatOpenAI  # noqa: F401
        except Exception:
            with _imports_lock:
                _imports_started = False
            # 发送时仍由正常路径加载并提供错误提示。
            log.debug("未能提前加载聊天依赖", exc_info=True)

    threading.Thread(target=load, daemon=True, name="chat-imports").start()


class _AgentWorker(QThread):
    """Qt 只消费统一事件；执行、取消和最终状态由应用聊天服务管理。"""
    chunk = Signal(str)
    tool_used = Signal(str, str, str, str)
    meta = Signal(str, dict)
    done = Signal(str)
    failed = Signal(str)

    def __init__(self, agent, messages, *, service=None, context=None, plan=False):
        super().__init__()
        self.agent = agent
        self.messages = messages
        self.service = service or ChatRuntimeService()
        self.context = context
        self.plan = plan
        self.cancel_event = threading.Event()

    def request_stop(self):
        self.cancel_event.set()

    def run(self):
        completed = False
        def event(ev):
            nonlocal completed
            p = ev.payload
            if ev.kind == "text":
                self.chunk.emit(str(p.get("text", "")))
            elif ev.kind == "tool":
                self.tool_used.emit(str(p.get("tool_name", "")), str(p.get("args", "")),
                                    str(p.get("content", "")), str(p.get("status", "unknown")))
            elif ev.kind in ("meta", "reasoning", "confirmation", "error"):
                self.meta.emit(ev.kind, p)
            elif ev.kind == "completed":
                completed = True
                self.meta.emit("completed", p)
                if p.get("status") == "provider_error":
                    self.failed.emit(str(p.get("outcome", {}).get("reason") or "模型请求失败"))
                else:
                    self.done.emit(str(p.get("text", "")))
        try:
            self.service.execute(self.agent, self.messages, context=self.context,
                                 plan=self.plan, on_event=event,
                                 cancel_check=self.cancel_event.is_set)
            if not completed:
                self.failed.emit("本轮请求未正常结束")
        except Exception as exc:
            if not completed:
                self.failed.emit(_failure_message(exc))


__all__ = ["_AgentWorker", "prepare_chat_imports"]
