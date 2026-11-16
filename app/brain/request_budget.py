"""One request budget shared by Agent decisions and client protocol retries."""
from contextvars import ContextVar
from dataclasses import dataclass, field
import time


class RequestBudgetExceeded(RuntimeError):
    pass


@dataclass
class RequestBudget:
    max_requests: int = 12
    timeout_s: float = 300.0
    max_force_attempts: int = 2
    started: float = field(default_factory=time.monotonic)
    requests: int = 0
    force_attempts: int = 0
    tokens: int = 0
    reasons: list[str] = field(default_factory=list)

    @property
    def remaining(self):
        return max(0.0, self.timeout_s - (time.monotonic() - self.started))

    @property
    def can_force(self):
        return (self.force_attempts < self.max_force_attempts
                and self.requests < self.max_requests and self.remaining > 0)

    def claim(self, reason: str, *, force: bool = False):
        if self.remaining <= 0 or self.requests >= self.max_requests:
            raise RequestBudgetExceeded("本轮模型请求预算已用尽，请稍后重试。")
        if force and self.force_attempts >= self.max_force_attempts:
            raise RequestBudgetExceeded("模型未能调用工具，本轮已停止重复请求。")
        self.requests += 1
        self.force_attempts += int(force)
        self.reasons.append(reason)


current_request_budget: ContextVar[RequestBudget | None] = ContextVar(
    "agent_request_budget", default=None)


def model_budget_middleware():
    """Standard backend shares model-call limits and deadlines with ReAct."""
    import asyncio
    from langchain.agents.middleware import wrap_model_call

    @wrap_model_call
    async def request_limit(request, handler):
        budget = current_request_budget.get()
        if budget is None:
            return await handler(request)
        for attempt in range(3):
            budget.claim("standard_transport_retry" if attempt else "standard_model")
            try:
                response = await asyncio.wait_for(handler(request), timeout=budget.remaining)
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
            budget.tokens += int(usage.get("total_tokens") or 0)
        return response

    return request_limit
