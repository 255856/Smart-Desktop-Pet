"""唯一 LangChain 模型适配；单次生成不创建 Agent 或手写工具循环。"""
from __future__ import annotations

import asyncio
import contextvars
from contextlib import aclosing, suppress
import threading
from typing import AsyncIterator
import uuid

from app.agents.llm.response import ModelReply, ThinkBlockFilter, normalize_usage, sanitize_text
from app.agents.llm.token_ledger import next_request_index, record_usage
from app.agents.runtime.events import AgentEvent, RunContext, current_run_context
from app.agents.runtime.request_budget import RequestBudget, current_request_budget
from app.core.configuration.config import LLMConfig
from app.core.errors import LLMError
from app.core.execution_context import current_request_cancel

_TRANSIENT = (408, 409, 425, 429, 500, 502, 503, 504, 529)


def complete_sync(cfg: LLMConfig, messages, system_prompt: str = "", *,
                  timeout_s: float | None = None, tools=None, single_request: bool = False) -> ModelReply:
    """同步工具/脚本桥；模型始终在其所属 loop 内创建、使用和关闭。"""
    async def generate():
        async with LangChainModelProvider(cfg, system_prompt, timeout_s=timeout_s,
                                          single_request=single_request) as client:
            return await client.complete(messages, tools=tools,
                                         cancel_check=current_request_cancel.get())

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(generate())
    # 同步工具可能被宿主直接调用；不能在运行中的 loop 上嵌套 asyncio.run。
    result = {}

    def drive():
        try:
            result["reply"] = asyncio.run(generate())
        except BaseException as exc:
            result["error"] = exc

    thread = threading.Thread(target=contextvars.copy_context().run, args=(drive,),
                              name="model-generation", daemon=True)
    thread.start()
    thread.join()
    if "error" in result:
        raise result["error"]
    return result["reply"]


def create_model(cfg: LLMConfig, *, stream: bool | None = None,
                 timeout_s: float | None = None, single_request: bool = False):
    from langchain_openai import ChatOpenAI
    from openai import DefaultAsyncHttpxClient, DefaultHttpxClient

    # LangChain 默认按地址/超时缓存 transport；关闭一轮会误关其他实例的连接。
    # 明确传入本模型独占的客户端，让资源所有权与每轮关闭保持一致。
    timeout = cfg.timeout if timeout_s is None else (timeout_s or None)
    # 单次授权只覆盖用户看到的地址，不允许自动转发或通过环境代理转交窗口画面。
    options = {"follow_redirects": False, "trust_env": False} if single_request else {}

    kwargs = dict(base_url=cfg.base_url, api_key=cfg.api_key or "EMPTY",
                  model=cfg.model, temperature=cfg.temperature,
                  max_tokens=cfg.max_tokens,
                  timeout=timeout,
                  http_client=DefaultHttpxClient(timeout=timeout, **options),
                  http_async_client=DefaultAsyncHttpxClient(timeout=timeout, **options),
                  streaming=cfg.stream if stream is None else stream,
                  stream_usage=True, max_retries=0)
    if cfg.reasoning_effort:
        kwargs["reasoning_effort"] = cfg.reasoning_effort
    return ChatOpenAI(**kwargs)


async def close_model(model) -> None:
    """关闭 SDK 所拥有的连接，始终在创建它的事件循环中执行。"""
    try:
        client = getattr(model, "root_async_client", None) or getattr(model, "http_async_client", None)
        if client is not None and hasattr(client, "aclose"):
            await client.aclose()
        elif client is not None and asyncio.iscoroutinefunction(getattr(client, "close", None)):
            await client.close()
    finally:
        client = getattr(model, "root_client", None) or getattr(model, "http_client", None)
        if client is not None and hasattr(client, "close"):
            client.close()


def _text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(p.get("text", "") for p in content
                       if isinstance(p, dict) and p.get("type") == "text")
    return ""


class LangChainModelProvider:
    def __init__(self, cfg: LLMConfig, system_prompt: str = "", *,
                 timeout_s: float | None = None, single_request: bool = False):
        self.cfg = cfg
        self.single_request = single_request
        self.system_prompt = system_prompt
        self.timeout_s = cfg.timeout if timeout_s is None else timeout_s
        self._model = None
        self._loop = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        await self.aclose()

    def _get_model(self):
        loop = asyncio.get_running_loop()
        if self._loop is not None and self._loop is not loop:
            raise RuntimeError("模型连接不能跨事件循环复用")
        if self._model is None:
            self._loop = loop
            self._model = create_model(self.cfg, timeout_s=self.timeout_s, single_request=self.single_request)
        return self._model

    async def aclose(self) -> None:
        if self._model is not None:
            if self._loop is not asyncio.get_running_loop():
                raise RuntimeError("请在创建模型的事件循环中关闭连接")
            model, self._model = self._model, None
            await close_model(model)

    def _messages(self, messages):
        from langchain_core.messages import convert_to_messages

        full = [{"role": "system", "content": self.system_prompt}] if self.system_prompt else []
        for m in messages:
            full.append(m if isinstance(m, dict) else
                        {"role": m.role, "content": m.content} if hasattr(m, "role") else m)
        return convert_to_messages(full)

    def _context(self, context):
        existing = context or current_run_context.get()
        if existing is not None:
            return existing
        rid = uuid.uuid4().hex
        budget = current_request_budget.get() or RequestBudget(
            timeout_s=self.timeout_s or 300)
        return RunContext(rid, rid, "background", budget, origin="background")

    async def _wait(self, awaitable, context, cancel_check):
        task = asyncio.ensure_future(awaitable)
        try:
            while True:
                if cancel_check and cancel_check():
                    raise asyncio.CancelledError
                if context.budget.remaining <= 0:
                    raise TimeoutError("本轮模型请求已超时")
                done, _ = await asyncio.wait({task}, timeout=min(.05, context.budget.remaining))
                if done:
                    return task.result()
        finally:
            if not task.done():
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

    def _usage(self, message, context, request_index, retry):
        raw = getattr(message, "usage_metadata", None)
        if not raw:
            raw = (getattr(message, "response_metadata", None) or {}).get("token_usage", {})
        usage = normalize_usage(raw or {})
        context.budget.add_tokens(usage.get("total_tokens", 0))
        record_usage(usage, backend="langchain", model=self.cfg.model,
                     session_id=context.thread_id, request_index=request_index, retry=retry)
        return usage

    async def complete(self, messages, *, context: RunContext | None = None,
                       cancel_check=None, tools=None) -> ModelReply:
        context = self._context(context)
        cancel_check = cancel_check or current_request_cancel.get()
        model = self._get_model()
        if tools:
            model = model.bind_tools(tools)
        converted = self._messages(messages)
        request_index = next_request_index()
        for retry in range(3):
            context.budget.claim("model_retry" if retry else "model")
            try:
                # 工具中的识图、摘要等子请求只能作为工具结果返回，不能被父图
                # 的 messages 流再次当作桌宠正文播出；计费和根预算仍照常记录。
                reply = await self._wait(model.ainvoke(
                    converted, config={"tags": ["nostream"]}), context, cancel_check)
                usage = self._usage(reply, context, request_index, retry)
                from app.modules.voice.character import parse_reply
                parsed = parse_reply(_text(reply.content))
                return ModelReply(sanitize_text(_text(reply.content)), usage,
                                  (reply.response_metadata or {}).get("finish_reason", ""),
                                  tuple(getattr(reply, "tool_calls", ()) or ()),
                                  _text(reply.content),
                                  parsed.emotion.value if parsed.tag_found else "")
            except Exception as exc:
                if self.single_request or getattr(exc, "status_code", None) not in _TRANSIENT or retry == 2:
                    raise
                await self._wait(asyncio.sleep(1.5 * (retry + 1)), context, cancel_check)
        raise LLMError("模型未返回有效结果")

    async def stream(self, messages, *, context: RunContext | None = None,
                     cancel_check=None) -> AsyncIterator[AgentEvent]:
        context = self._context(context)
        cancel_check = cancel_check or current_request_cancel.get()
        if not self.cfg.stream:
            reply = await self.complete(messages, context=context, cancel_check=cancel_check)
            if reply.text:
                yield AgentEvent("text", context.run_id, {"text": reply.text})
            yield AgentEvent("completed", context.run_id,
                             {"text": reply.text, "usage": reply.usage, "status": "chat",
                              "emotion": reply.emotion})
            return
        model = self._get_model()
        request_index = next_request_index()
        for retry in range(3):
            context.budget.claim("stream_retry" if retry else "stream")
            emitted = False
            aggregate = None
            pieces = []
            think_filter = ThinkBlockFilter()
            usage_recorded = False
            try:
                async with aclosing(model.astream(self._messages(messages))) as stream:
                    while True:
                        try:
                            chunk = await self._wait(anext(stream), context, cancel_check)
                        except StopAsyncIteration:
                            break
                        aggregate = chunk if aggregate is None else aggregate + chunk
                        text = think_filter.feed(_text(chunk.content))
                        if text:
                            emitted = True
                            pieces.append(text)
                            yield AgentEvent("text", context.run_id, {"text": text})
                tail = think_filter.flush()
                if tail:
                    pieces.append(tail)
                    yield AgentEvent("text", context.run_id, {"text": tail})
                usage = self._usage(aggregate, context, request_index, retry)
                usage_recorded = True
                from app.modules.voice.character import parse_reply
                parsed = parse_reply("".join(pieces))
                yield AgentEvent("completed", context.run_id,
                                 {"text": sanitize_text("".join(pieces)), "usage": usage,
                                  "status": "chat", "emotion": parsed.emotion.value if parsed.tag_found else ""})
                return
            except Exception as exc:
                if emitted or self.single_request or getattr(exc, "status_code", None) not in _TRANSIENT or retry == 2:
                    raise
                await self._wait(asyncio.sleep(1.5 * (retry + 1)), context, cancel_check)
            finally:
                # 取消或断流仍可能已经计费，只记录已收到的真实用量。
                if aggregate is not None and not usage_recorded:
                    self._usage(aggregate, context, request_index, retry)
