"""应用持有的聊天执行服务；Qt 与本地网页复用请求、会话和取消。"""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import asdict, dataclass, field
import threading
from concurrent.futures import ThreadPoolExecutor
import uuid
import logging

from app.agents.runtime.events import AgentEvent, RunContext
from app.agents.runtime.request_budget import RequestBudget

log = logging.getLogger(__name__)


@dataclass
class _Run:
    context: RunContext
    request_id: str
    status: str = "running"
    cancel: threading.Event = field(default_factory=threading.Event)
    events: list[AgentEvent] = field(default_factory=list)
    text: str = ""


class ChatRuntimeService:
    def __init__(self, agent_factory=None, *, snapshot_provider=None, feedback=None,
                 max_active: int = 2):
        self.agent_factory = agent_factory
        self.snapshot_provider = snapshot_provider
        self.feedback = feedback
        self._lock = threading.RLock()
        self._runs: OrderedDict[str, _Run] = OrderedDict()
        self._requests = {}
        self._active_threads = set()
        self._history = {}
        self._max_active = max_active
        self._closed = False
        self._executor = ThreadPoolExecutor(max_workers=max_active, thread_name_prefix="chat-runtime")

    def _start(self, thread_id, request_id, *, origin="user", context=None):
        with self._lock:
            if self._closed:
                raise RuntimeError("聊天服务已经关闭")
            key = (thread_id, request_id)
            if key in self._requests:
                if self._requests[key] not in self._runs:
                    raise RuntimeError("该请求已过期，请查询历史；不会重复执行")
                return self._runs[self._requests[key]], False
            if thread_id in self._active_threads or len(self._active_threads) >= self._max_active:
                raise RuntimeError("当前会话正在回复，请稍后再试")
            rid = uuid.uuid4().hex
            snapshot = self.snapshot_provider() if self.snapshot_provider else None
            ctx = context or RunContext(rid, rid, thread_id, RequestBudget(),
                                        origin=origin, snapshot=snapshot)
            record = _Run(ctx, request_id)
            self._runs[ctx.run_id] = record
            self._requests[key] = ctx.run_id
            self._active_threads.add(thread_id)
            # 保留幂等键直到服务退出；被裁剪的请求也不能重新执行副作用。
            while len(self._runs) > 128:
                removable = next((k for k, v in self._runs.items() if v.status != "running"), None)
                if removable is None:
                    break
                self._runs.pop(removable)
            return record, True

    def execute(self, agent, messages, *, on_event, cancel_check=None,
                request_id=None, context=None, plan=False):
        thread_id = context.thread_id if context else agent.thread_id
        record, fresh = self._start(thread_id, request_id or uuid.uuid4().hex,
                                     origin="background" if plan else "user", context=context)
        if not fresh:
            for event in record.events:
                on_event(event)
            return record.context.run_id
        self._drive(record, agent, messages, on_event, cancel_check, plan)
        return record.context.run_id

    def _drive(self, record, agent, messages, on_event, cancel_check=None, plan=False):
        def cancelled():
            return record.cancel.is_set() or bool(cancel_check and cancel_check())

        def emit(event):
            with self._lock:
                payload = {**event.payload, "seq": len(record.events) + 1}
                event = AgentEvent(event.kind, event.run_id, payload)
                record.events.append(event)
                if event.kind == "text":
                    record.text += str(payload.get("text", ""))
                if len(record.text) > 2_000_000 or len(record.events) > 8192:
                    record.cancel.set()
                    raise RuntimeError("本轮输出已达到上限")
                if event.kind == "completed":
                    record.text = str(payload.get("text", record.text))
                    record.status = str(payload.get("status", "unknown"))
            on_event(event)
            if event.kind in ("tool", "completed"):
                self._trace(record, event)

        try:
            agent.run_sync_streaming(messages, context=record.context,
                                     cancel_check=cancelled, on_event=emit, plan=plan)
        except Exception as exc:
            if record.status == "running":
                status = "cancelled" if cancelled() else "provider_error"
                emit(AgentEvent("error", record.context.run_id,
                                {"status": status, "message": str(exc)}))
                emit(AgentEvent("completed", record.context.run_id,
                                {"status": status, "text": record.text}))
        finally:
            if self.feedback and not plan and record.status != "awaiting_confirmation":
                try:
                    self.feedback(record.context, tuple(record.events))
                except Exception:
                    log.exception("请求结果反馈投递失败")
            with self._lock:
                self._active_threads.discard(record.context.thread_id)
            try:
                agent.close()
            except Exception:
                log.exception("请求资源关闭失败")

    def submit(self, thread_id: str, text: str, *, request_id: str, on_event) -> str:
        if not self.agent_factory:
            raise RuntimeError("桌宠聊天服务尚未连接")
        record, fresh = self._start(thread_id, request_id)
        if fresh:
            def work():
                try:
                    agent = self.agent_factory(thread_id)
                    with self._lock:
                        messages = list(self._history.get(thread_id, []))[-40:]
                    messages.append({"role": "user", "content": text})
                    self._drive(record, agent, messages, on_event)
                    with self._lock:
                        self._history[thread_id] = (messages + [{"role": "assistant", "content": record.text}])[-40:]
                except Exception as exc:
                    with self._lock:
                        record.status = "provider_error"
                        self._active_threads.discard(thread_id)
                    on_event(AgentEvent("error", record.context.run_id, {"message": str(exc)}))
                    on_event(AgentEvent("completed", record.context.run_id, {"status": "provider_error"}))
            self._executor.submit(work)
        else:
            for event in tuple(record.events):
                on_event(event)
        return record.context.run_id

    def cancel(self, run_id: str):
        with self._lock:
            self._runs[run_id].cancel.set()

    @staticmethod
    def _trace(record, event):
        from app.agents.memory._companion_log import trace_decision
        ctx, budget = record.context, record.context.budget
        q = ctx.snapshot.quantize() if ctx.snapshot else {}
        trace_decision(thread_id=ctx.thread_id, tool=event.payload.get("tool_name", ""),
            risk=0, decision=event.payload.get("status", "unknown"),
            sat=q.get("satiety", "MID"), mood=q.get("mood", "MID"),
            level=q.get("level", "MID"), favor=q.get("favor", "MID"), source=event.kind,
            run_id=event.run_id, root_run_id=ctx.root_run_id,
            parent_run_id=event.payload.get("parent_run_id"),
            tool_call_id=event.payload.get("tool_call_id", ""),
            args_digest=event.payload.get("args_digest", ""),
            state_version=ctx.snapshot.version if ctx.snapshot else 0,
            reason=event.payload.get("outcome", {}).get("reason", "真实执行结果"),
            snapshot=asdict(ctx.snapshot) if ctx.snapshot else None,
            budget={"requests": budget.requests, "max_requests": budget.max_requests,
                    "tools": budget.tool_calls, "max_tools": budget.max_tool_calls,
                    "tool_seconds": budget.tool_seconds, "tool_limit_seconds": budget.tool_budget_seconds,
                    "subtasks": budget.subtasks, "max_subtasks": budget.max_subtasks})

    def get_run(self, run_id: str) -> dict:
        with self._lock:
            run = self._runs[run_id]
            return {"run_id": run_id, "thread_id": run.context.thread_id,
                    "status": run.status, "text": run.text,
                    "events": [asdict(e) for e in run.events]}

    def close(self):
        with self._lock:
            self._closed = True
            for record in self._runs.values():
                record.cancel.set()
        self._executor.shutdown(wait=True, cancel_futures=True)
