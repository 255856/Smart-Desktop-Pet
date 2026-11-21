"""One request budget shared by Agent decisions and client protocol retries."""
from contextvars import ContextVar
from dataclasses import dataclass, field
import threading
import time

from app.core.execution_context import current_request_cancel  # noqa: F401


class RequestBudgetExceeded(RuntimeError):
    pass


@dataclass
class RequestBudget:
    max_requests: int = 24
    timeout_s: float = 600.0
    max_force_attempts: int = 2
    started: float = field(default_factory=time.monotonic)
    requests: int = 0
    force_attempts: int = 0
    tokens: int = 0
    max_tool_calls: int = 64
    tool_budget_seconds: float = 240.0
    max_subtasks: int = 2
    tool_calls: int = 0
    subtasks: int = 0
    tool_seconds: float = 0.0
    policy_applied: bool = False
    _active_tools: dict = field(default_factory=dict, repr=False)
    reasons: list[str] = field(default_factory=list)

    _lock: threading.RLock = field(default_factory=threading.RLock, repr=False, compare=False)

    @classmethod
    def from_config(cls, config, *, timeout=None):
        return cls(max_requests=config.max_model_requests, max_tool_calls=config.max_tool_calls,
                   tool_budget_seconds=config.tool_budget_seconds, max_subtasks=config.max_subtasks,
                   timeout_s=config.request_timeout_seconds if timeout is None else timeout)

    def add_tokens(self, count: int):
        with self._lock:
            self.tokens += count

    @property
    def remaining(self):
        return max(0.0, self.timeout_s - (time.monotonic() - self.started))

    @property
    def can_force(self):
        with self._lock:
            return (self.force_attempts < self.max_force_attempts
                    and self.requests < self.max_requests and self.remaining > 0)

    def claim(self, reason: str, *, force: bool = False):
        with self._lock:
            if self.remaining <= 0 or self.requests >= self.max_requests:
                reason = ("整体时间" if self.remaining <= 0 else f"模型请求次数 {self.requests}/{self.max_requests}")
                raise RequestBudgetExceeded(f"本轮{reason}预算已用尽，已执行结果保留，可继续处理未完成部分。")
            if force and self.force_attempts >= self.max_force_attempts:
                raise RequestBudgetExceeded("模型未能调用工具，本轮已停止重复请求。")
            self.requests += 1
            self.force_attempts += int(force)
            self.reasons.append(reason)

    def apply_policy(self, snapshot, limits=None):
        from types import SimpleNamespace
        from app.agents.prompting.companion_policy import build_budget_policy
        with self._lock:
            if self.policy_applied:
                return
            if limits is not None:
                self.max_requests = min(self.max_requests, limits.max_model_requests)
                self.max_tool_calls = min(self.max_tool_calls, limits.max_tool_calls)
                self.tool_budget_seconds = min(self.tool_budget_seconds, limits.tool_budget_seconds)
                self.max_subtasks = min(self.max_subtasks, limits.max_subtasks)
                self.timeout_s = min(self.timeout_s, getattr(limits, "request_timeout_seconds", self.timeout_s))
            policy = build_budget_policy(snapshot, SimpleNamespace(
                max_requests=self.max_requests, max_tool_calls=self.max_tool_calls,
                tool_budget_seconds=self.tool_budget_seconds, max_subtasks=self.max_subtasks))
            for key in ("max_requests", "max_tool_calls", "tool_budget_seconds", "max_subtasks"):
                setattr(self, key, getattr(policy, key))
            self.policy_applied = True
            self.reasons.append(policy.reason)

    @property
    def tool_remaining(self):
        with self._lock:
            active = sum(time.monotonic() - started for started in self._active_tools.values())
            return max(0.0, self.tool_budget_seconds - self.tool_seconds - active)

    def begin_tool(self, name):
        """确认完成后原子扣次数；等待确认不计工具执行时间。"""
        import uuid
        with self._lock:
            if self.remaining <= 0:
                raise RequestBudgetExceeded("整体时间预算已用尽，未执行新工具。")
            if self.max_requests <= 0:
                raise RequestBudgetExceeded("模型请求额度为 0，未执行工具。")
            if self.tool_calls >= self.max_tool_calls:
                raise RequestBudgetExceeded(f"工具调用次数已达 {self.tool_calls}/{self.max_tool_calls}，未执行新工具。")
            if self.tool_remaining <= 0:
                raise RequestBudgetExceeded(f"工具执行时间已达 {self.tool_budget_seconds:g} 秒，未执行新工具。")
            if name == "Task" and self.subtasks >= self.max_subtasks:
                raise RequestBudgetExceeded("子任务预算已用尽。")
            self.tool_calls += 1
            self.subtasks += int(name == "Task")
            ticket = uuid.uuid4().hex
            if name != "Task":
                self._active_tools[ticket] = time.monotonic()
            return ticket

    def finish_tool(self, ticket):
        with self._lock:
            started = self._active_tools.pop(ticket, None)
            if started is not None:
                self.tool_seconds += max(0, time.monotonic() - started)


current_request_budget: ContextVar[RequestBudget | None] = ContextVar(
    "agent_request_budget", default=None)


def model_budget_middleware():
    """Enforce shared model-call limits and deadlines in LangChain."""
    import asyncio
    from contextlib import suppress
    from langchain.agents.middleware import wrap_model_call

    @wrap_model_call
    async def request_limit(request, handler):
        budget = current_request_budget.get()
        if budget is None:
            return await handler(request)
        from langchain_core.messages import HumanMessage
        # 预留最后一次请求用于汇报；工具结果之后仍让模型看到实时余量。
        closing = (budget.requests >= budget.max_requests - 1
                   or budget.tool_calls >= budget.max_tool_calls or budget.tool_remaining <= 0)
        notice = (f"本轮执行预算：模型请求剩余 {max(0, budget.max_requests-budget.requests)} 次（含本次），"
                  f"工具调用剩余 {max(0, budget.max_tool_calls-budget.tool_calls)} 次，"
                  f"工具执行剩余 {budget.tool_remaining:.1f} 秒，整体剩余 {budget.remaining:.1f} 秒。"
                  "优先完成当前核心需求；合并独立读取，避免反复扫描整个项目。"
                  "不要追加需求，为文件检查和结果汇报留出额度。")
        from app.modules.chat.sticker_policy import instruction
        notice += instruction()
        if closing:
            notice += "本次只汇报已有证据：说明已完成的文件、尚未完成项和下一步，不能声称全部完成。"
            from app.agents.runtime.events import AgentEvent, current_event_sink, current_run_context
            ctx, sink = current_run_context.get(), current_event_sink.get()
            if ctx is not None and sink:
                sink(AgentEvent("meta", ctx.run_id, {"event": "budget_closing",
                    "reason": "执行预算已到收尾边界，停止追加工具并汇报现有结果"}))
        last_user = next((i for i in range(len(request.messages)-1, -1, -1)
                          if isinstance(request.messages[i], HumanMessage)), 0)
        request = request.override(messages=[*request.messages[:last_user], HumanMessage(content=notice),
                                             *request.messages[last_user:]],
                                   **({"tools": []} if closing else {}))

        async def invoke():
            task = asyncio.create_task(handler(request))
            try:
                while True:
                    cancel = current_request_cancel.get()
                    if cancel and cancel():
                        raise RequestBudgetExceeded("cancelled")
                    if budget.remaining <= 0:
                        raise RequestBudgetExceeded("本轮模型请求已超时，请稍后重试。")
                    done, _ = await asyncio.wait({task}, timeout=min(0.05, budget.remaining))
                    if done:
                        return task.result()
            finally:
                if not task.done():
                    task.cancel()
                    with suppress(asyncio.CancelledError):
                        await task

        for attempt in range(3):
            budget.claim("standard_transport_retry" if attempt else "standard_model")
            try:
                response = await invoke()
                break
            except Exception as exc:
                # HTTP status errors precede response content; never retry a
                # partially emitted stream or arbitrary application exception.
                if (getattr(exc, "status_code", None) not in
                        (408, 409, 425, 429, 500, 502, 503, 504, 529) or attempt == 2):
                    raise
                delay = 1.5 * (attempt + 1)
                if budget.remaining <= delay:
                    raise RequestBudgetExceeded("本轮模型请求已超时，请稍后重试。") from exc
                await asyncio.sleep(delay)
        for message in getattr(response, "result", []):
            usage = getattr(message, "usage_metadata", None) or {}
            budget.add_tokens(int(usage.get("total_tokens") or 0))
        return response

    return request_limit
