"""应用持有的聊天执行服务；Qt 与本地网页复用请求、会话和取消。"""
from __future__ import annotations

from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, replace
import threading
from concurrent.futures import ThreadPoolExecutor
import uuid
import logging
import time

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
    size: int = 0
    observed_at: float = field(default_factory=time.monotonic)
    owns_budget: bool = False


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
        self._history = OrderedDict()
        self._max_active = max_active
        self._closed = False
        self._proactive = {"seq": 0, "text": ""}
        self._executor = ThreadPoolExecutor(max_workers=max_active, thread_name_prefix="chat-runtime")

    @contextmanager
    def maintenance_window(self):
        """暂停接收新任务，避免调试修改与运行中的状态反馈交叉。"""
        with self._lock:
            if self._active_threads:
                raise ValueError("桌宠正在执行任务，请结束或取消任务后修改状态")
            yield

    def _start(self, thread_id, request_id, *, origin="user", context=None):
        with self._lock:
            if self._closed:
                raise RuntimeError("聊天服务已经关闭")
            key = (thread_id, request_id)
            if key in self._requests:
                if self._requests[key] not in self._runs:
                    raise RuntimeError("该请求已过期，请查询历史；不会重复执行")
                return self._runs[self._requests[key]], False
            if len(self._requests) >= 4096:
                raise RuntimeError("本次启动的请求数已达上限，请重启桌宠后继续")
            if thread_id in self._active_threads or len(self._active_threads) >= self._max_active:
                raise RuntimeError("当前会话正在回复，请稍后再试")
            rid = uuid.uuid4().hex
            snapshot = self.snapshot_provider() if self.snapshot_provider else None
            ctx = context or RunContext(rid, rid, thread_id, RequestBudget(),
                                        origin=origin, snapshot=snapshot)
            record = _Run(ctx, request_id, owns_budget=context is None)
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
        if record.owns_budget and hasattr(agent, "cfg"):
            record.context = replace(record.context, budget=RequestBudget.from_config(agent.cfg))
        def cancelled():
            stale = (record.context.thread_id.startswith("web:")
                     and time.monotonic() - record.observed_at > 30)
            return record.cancel.is_set() or stale or bool(cancel_check and cancel_check())

        def emit(event):
            with self._lock:
                if record.status != "running":
                    return
                if event.kind not in ("error", "completed") and (
                        record.size + len(str(event.payload)) > 2_000_000
                        or len(record.events) >= 8190):
                    record.cancel.set()
                    raise RuntimeError("本轮输出已达到上限")
                payload = {**event.payload, "seq": len(record.events) + 1}
                event = AgentEvent(event.kind, event.run_id, payload)
                record.events.append(event)
                record.size += len(str(payload))
                if event.kind == "text":
                    record.text += str(payload.get("text", ""))
                if event.kind == "completed":
                    record.text = str(payload.get("text", record.text))
                    record.status = str(payload.get("status", "unknown"))
            try:
                on_event(event)
            except Exception:
                log.exception("聊天事件接收方失败")
            if event.kind in ("tool", "completed") or (
                event.kind == "meta" and str(event.payload.get("event", "")).startswith("project_")
            ):
                try:
                    self._trace(record, event)
                except Exception:
                    log.exception("聊天追踪写入失败")

        try:
            agent.run_sync_streaming(messages, context=record.context,
                                     cancel_check=cancelled, on_event=emit, plan=plan)
            if record.status == "running":
                emit(AgentEvent("completed", record.context.run_id,
                                {"status": "cancelled" if cancelled() else "unknown",
                                 "text": record.text}))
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

    def submit(self, thread_id: str, text: str, *, request_id: str, on_event=lambda event: None,
               agent_factory=None, history=None) -> str:
        for value, limit in ((thread_id, 128), (request_id, 128), (text, 16000)):
            if not isinstance(value, str) or not value.strip() or len(value) > limit:
                raise ValueError("会话、请求标识或消息长度无效")
        factory = agent_factory or self.agent_factory
        if not factory:
            raise RuntimeError("桌宠聊天服务尚未连接")
        record, fresh = self._start(thread_id, request_id)
        if fresh:
            def work():
                try:
                    agent = factory(thread_id)
                    with self._lock:
                        messages = list(self._history.get(thread_id, []) if history is None else history)[-40:]
                    messages.append({"role": "user", "content": text})
                    self._drive(record, agent, messages, on_event)
                    if history is not None:
                        return  # 外部会话自行维护权限隔离的历史。
                    with self._lock:
                        self._history[thread_id] = (messages + ([{"role": "assistant", "content": record.text}] if record.text else []))[-40:]
                        self._history.move_to_end(thread_id)
                        while len(self._history) > 128:
                            self._history.popitem(last=False)
                except Exception as exc:
                    with self._lock:
                        record.status = "provider_error"
                        record.events.extend([
                            AgentEvent("error", record.context.run_id,
                                       {"message": str(exc), "seq": 1}),
                            AgentEvent("completed", record.context.run_id,
                                       {"status": "provider_error", "seq": 2})])
                        self._active_threads.discard(thread_id)
                    for event in tuple(record.events):
                        on_event(event)
            self._executor.submit(work)
        else:
            for event in tuple(record.events):
                on_event(event)
        return record.context.run_id

    def cancel(self, run_id: str):
        with self._lock:
            self._runs[run_id].cancel.set()

    def is_cancelled(self, run_id):
        with self._lock:
            record = self._runs.get(run_id)
            return self._closed or record is None or record.cancel.is_set()

    @staticmethod
    def _trace(record, event):
        from app.agents.memory._companion_log import trace_decision
        ctx, budget = record.context, record.context.budget
        q = ctx.snapshot.quantize() if ctx.snapshot else {}
        trace_decision(thread_id=ctx.thread_id, tool=event.payload.get("tool_name", ""),
            risk=0, decision=event.payload.get("status", "unknown"),
            sat=q.get("satiety", "MID"), mood=q.get("mood", "MID"),
            level=q.get("level", "MID"), favor=q.get("favor", "MID"),
            source=event.payload.get("event", event.kind) if event.kind == "meta" else event.kind,
            run_id=event.run_id, root_run_id=ctx.root_run_id,
            parent_run_id=event.payload.get("parent_run_id"),
            tool_call_id=event.payload.get("tool_call_id", ""),
            args_digest=event.payload.get("args_digest", ""),
            state_version=ctx.snapshot.version if ctx.snapshot else 0,
            reason=event.payload.get("text") or event.payload.get("reason")
                or event.payload.get("outcome", {}).get("reason", "真实执行结果"),
            snapshot=asdict(ctx.snapshot) if ctx.snapshot else None,
            budget={"requests": budget.requests, "max_requests": budget.max_requests,
                    "tools": budget.tool_calls, "max_tools": budget.max_tool_calls,
                    "tool_seconds": budget.tool_seconds, "tool_limit_seconds": budget.tool_budget_seconds,
                    "subtasks": budget.subtasks, "max_subtasks": budget.max_subtasks})

    def get_run(self, run_id: str, after_seq: int = 0) -> dict:
        with self._lock:
            run = self._runs[run_id]
            run.observed_at = time.monotonic()
            if after_seq < 0 or after_seq > len(run.events):
                raise ValueError("事件游标无效")
            return {"run_id": run_id, "thread_id": run.context.thread_id,
                    "status": run.status, "text": run.text,
                    "events": [asdict(e) for e in run.events[after_seq:after_seq + 128]],
                    "has_more": len(run.events) > after_seq + 128}

    def get_state(self) -> dict:
        snapshot = self.snapshot_provider() if self.snapshot_provider else None
        with self._lock:
            return {**(asdict(snapshot) if snapshot else {}), "proactive": dict(self._proactive)}

    def publish_proactive(self, text):
        with self._lock:
            self._proactive = {"seq": self._proactive["seq"] + 1, "text": str(text)[:4000]}

    def is_active(self):
        with self._lock:
            return bool(self._active_threads)

    def close(self):
        with self._lock:
            self._closed = True
            for record in self._runs.values():
                record.cancel.set()
        self._executor.shutdown(wait=True, cancel_futures=True)
