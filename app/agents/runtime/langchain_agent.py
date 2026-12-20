"""LangChain 标准后端（与轻量级后端并存）。"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import threading
from contextlib import aclosing, asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Callable, Optional

# LangChain / LangGraph（标准后端的核心）
from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    HumanMessage,
    RemoveMessage,
    ToolMessage,
)
from langchain_core.tools import StructuredTool

from app.core.configuration.config import (LLMConfig)
from app.agents.llm.response import (ThinkBlockFilter, build_usage_event, normalize_usage, sanitize_text)
from app.agents.llm.token_ledger import next_request_index, record_usage
from app.agents.tool_schema import tool_to_args_schema
from app.agents.prompting.prompt_layer import (build_dynamic_block, build_system_prompt,
                                    build_tool_handbook, load_style_guide)
from app.agents.tools import Tool, ToolRegistry
from app.agents.tools._core import classify_tool_result, ensure_failure_prefix, wrap_tool_fn

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# 重量级依赖延迟导入
#
# create_agent / ChatOpenAI / AsyncSqliteSaver 三个 import 实测：
#   langchain_openai                1.84 s
#   langchain.agents (create_agent) 1.00 s
#   langgraph.checkpoint.sqlite.aio 0.01 s
#
# 而它们只在**真的要用 standard 后端**时才需要。聊天窗原来在模块级 import 了
# 本模块 → 每次启动桌宠（哪怕用 lightweight 后端）都要白付这 ~1.1~1.8 秒。
#
# 现在改成「在用到的地方 import」：模块本身只留轻量的 langchain_core.messages
# （isinstance 判断 / 构造消息要用）。真正用到的三个函数里各自 import，
# 第一次调用之后 Python 会缓存模块，第二次起就没有额外开销了。
#
# 但 create_agent 以前是**模块级属性**，测试和手动验证脚本会用
# mock.patch("app.agents.runtime.langchain_agent.create_agent") 拦截 agent 创建。
# 为了不破坏这个约定，这里用 PEP 562 的模块级 __getattr__ 把这几个重依赖
# 按需暴露成模块属性：模块导入时不会真加载 langchain（启动不受影响），
# 第一次真正访问该属性时才导入并缓存进模块命名空间。
# ---------------------------------------------------------------------------

_LAZY_ATTRS = {
    "create_agent": ("langchain.agents", "create_agent"),
    "ChatOpenAI": ("langchain_openai", "ChatOpenAI"),
    "AsyncSqliteSaver": ("langgraph.checkpoint.sqlite.aio", "AsyncSqliteSaver"),
}


def __getattr__(name: str):
    """PEP 562：重依赖按需暴露成模块属性（保持旧的 mock.patch 约定）。"""
    target = _LAZY_ATTRS.get(name)
    if target is None:
        raise AttributeError(
            f"module {__name__!r} has no attribute {name!r}")
    import importlib
    mod_name, attr = target
    try:
        value = getattr(importlib.import_module(mod_name), attr)
    except ImportError as e:  # pragma: no cover - 环境没装 langchain
        raise ImportError(
            "请先安装 langchain>=1.0: pip install langchain langchain-openai "
            "langgraph langgraph-checkpoint-sqlite"
        ) from e
    # 缓存进模块命名空间：后续访问直接命中，不再走 __getattr__
    globals()[name] = value
    return value


# 派生 session_id 前缀（chat_window 按人设派生："char:<人设名>:main"）。
# 这种 id 不登记在 SessionStore 里，直接当 thread_id 用；其余未知 id 照旧报错。
_DERIVED_SESSION_PREFIX = "char:"


def _text_fingerprint(text: str) -> str:
    """文本指纹（sha1 前 16 位）—— 判断「记忆块变了没」。

    standard 后端的 agent 只构建一次，记忆块被烘进 system prompt
    于是会话中写入的新事实永远进不了 prompt（主人说「记住我明天要交房租」，
    桌宠下一轮照样当没听见）。共享层（prompt_layer）每次都重算记忆块，
    **内容**是活的；过期的是 agent 实例。

    这里用记忆块的指纹做廉价变更检测：变了才重建 agent（保住编译好的图 +
    checkpointer 状态），没变就原样复用 —— 不是每轮重建。
    """
    return hashlib.sha1((text or "").encode("utf-8")).hexdigest()[:16]


# 内部 Tool → LangChain StructuredTool 的适配器
def _internal_tool_to_langchain(tool: Tool, registry=None) -> StructuredTool:
    """把桌宠的 Tool(name, description, parameters, fn) 包装为 LangChain StructuredTool。

    args_schema 必须来自**手写 JSON Schema**（tool.parameters），不能靠
    from_function 从 fn 签名反推：反推会把属性描述 / enum / min-max 全丢掉，
    还会把 run_script 的 args 改名成 v__args（撞 BaseTool.args），
    两种调用方式都失败。转换见 app/agents/tool_schema.py。

    调用统一进入 ToolRegistry.execute，使用统一的原始参数校验、
    白名单/等级与结果信封。wrap_tool_fn 只适配标准后端的文本结果和单次超时。
    """
    if registry is None:
        registry = ToolRegistry()
        registry.register(tool)

    def execute(**kwargs):
        return registry.execute(tool.name, kwargs)

    class RegistryTool(StructuredTool):
        # Preserve the original JSON values for the shared execution service.
        # Pydantic coercion/default insertion must not change validator semantics.
        def _to_args_and_kwargs(self, tool_input, tool_call_id=None):
            if isinstance(tool_input, dict):
                return (), dict(tool_input)
            return super()._to_args_and_kwargs(tool_input, tool_call_id)

    return RegistryTool.from_function(
        func=wrap_tool_fn(tool.name, execute, return_artifact=True),
        name=tool.name,
        description=tool.description,
        args_schema=tool_to_args_schema(tool),
        parse_docstring=False,
        response_format="content_and_artifact",
    )


def convert_tools(registry: ToolRegistry) -> list[StructuredTool]:
    """批量转换 ToolRegistry → LangChain tool 列表。"""
    return [_internal_tool_to_langchain(t, registry) for t in registry._tools.values()]


def convert_tools_for_level(registry: ToolRegistry, level: int) -> list[StructuredTool]:
    """按等级过滤后转换 ToolRegistry → LangChain tool 列表。

    白名单语义（标准后端）：白名单外的工具**不下发**给模型
    模型点名也调不到（LangChain 的 ToolNode 只认下发过的工具，
    硬造一个 tool_call 只会拿到「not a valid tool」，工具本体不会执行）。
    两后端均在 registry.execute 再检查执行期白名单，动态变更同样生效。
    两边都要堵的洞：Task 派出去的子 agent —— 它的注册表现在也 seal 过，
    白名单对它同样生效（见 _build_subagent_registry）。
    """
    return [_internal_tool_to_langchain(t, registry) for t in registry.tools_for_level(level)]


# 主类
# LangChainAgentConfig 住在轻量模块 app/agents/runtime/langchain_config.py，
# 这里再导出一次，老的 `from app.agents.runtime.langchain_agent import LangChainAgentConfig`
# 写法继续可用（见本文件末尾 __all__）。
from app.agents.runtime.langchain_config import LangChainAgentConfig  # noqa: E402


class _PersistentLoop:
    """管理一个专属后台线程 + 持久 event loop，专门跑 LangChain 的 astream。

    所有 LangChain 资源（httpx client、AsyncSqliteSaver）都在这个 loop 里创建，
    永不切换 loop → 彻底避免 "Event loop is closed" 问题。
    """
    # 后台线程冷启动超时（LangChain 1.0+ 第一次 import 慢）
    _START_TIMEOUT_S = 30.0

    def __init__(self) -> None:
        self.loop: Optional[asyncio.AbstractEventLoop] = None
        self.thread: Optional[threading.Thread] = None
        self._ready = threading.Event()
        self._runner_exc: Optional[BaseException] = None   # 记录线程里 import / 设 loop 失败

    def start(self) -> None:
        if self.thread is not None:
            return
        self._ready.clear()
        self._runner_exc = None

        def _runner():
            try:  # 记录 import 失败等异常，start() 收到 _ready 超时后能看到
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                self.loop = loop
                self._ready.set()
                try:
                    loop.run_forever()
                finally:
                    loop.close()
                    self.loop = None
            except BaseException as e:  # noqa: BLE001
                # 记录 import 失败等异常,start() 收到 _ready 超时后能看到
                self._runner_exc = e
                self._ready.set()   # 解锁 start() 的 wait,让 raise 出去
                raise

        self.thread = threading.Thread(target=_runner, daemon=True, name="lc-persistent-loop")
        self.thread.start()
        got_ready = self._ready.wait(timeout=self._START_TIMEOUT_S)
        if not got_ready:
            log.error(
                "LangChain 后台 loop 启动超时（>%.0fs）。可能 LangChain 包导入慢或线程卡死。",
                self._START_TIMEOUT_S,
            )
            self.thread = None
            raise RuntimeError(
                f"LangChain 后台 loop 启动超时（>{self._START_TIMEOUT_S:.0f}s）"
            )
        if self._runner_exc is not None:
            log.error("LangChain 后台 loop 启动失败: %r", self._runner_exc)
            self.thread = None
            raise RuntimeError(f"LangChain 后台 loop 启动失败: {self._runner_exc!r}")

    def stop(self) -> None:
        if self.loop is not None:
            try:
                self.loop.call_soon_threadsafe(self.loop.stop)
            except Exception:  # noqa: BLE001
                pass
        if self.thread is not None:
            self.thread.join(timeout=2)
            self.thread = None

    def run_coro(self, coro: Any, timeout: Optional[float] = None,
                 cancel_check=None) -> Any:
        import concurrent.futures
        import time
        if self.loop is None:
            try:
                self.start()
            except BaseException:
                coro.close()
                raise
        if self.loop is None or threading.current_thread() is self.thread:
            coro.close()
            raise RuntimeError("无法在当前线程同步等待 LangChain 持久 loop")
        if cancel_check and cancel_check():
            coro.close()
            raise concurrent.futures.CancelledError("用户已取消")
        if timeout is not None and timeout <= 0:
            coro.close()
            raise TimeoutError("LangChain 请求超时，未开始执行")
        finished = threading.Event()
        started = False
        abandoned = False
        start_lock = threading.Lock()

        cancelled = threading.Event()
        from app.core.execution_context import current_request_cancel
        upstream_cancel = current_request_cancel.get()

        async def drive():
            nonlocal started
            with start_lock:
                if abandoned:
                    return None
                started = True
            token = current_request_cancel.set(
                lambda: cancelled.is_set() or bool(upstream_cancel and upstream_cancel()))
            try:
                return await coro
            finally:
                current_request_cancel.reset(token)
                finished.set()

        future = asyncio.run_coroutine_threadsafe(drive(), self.loop)
        deadline = None if timeout is None else time.monotonic() + timeout
        try:
            while True:
                if cancel_check and cancel_check():
                    raise concurrent.futures.CancelledError("用户已取消")
                remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
                try:
                    return future.result(timeout=min(0.05, remaining) if cancel_check else remaining)
                except concurrent.futures.TimeoutError:
                    if future.done():
                        return future.result()
                    if deadline is not None and time.monotonic() >= deadline:
                        raise
        except (concurrent.futures.TimeoutError, concurrent.futures.CancelledError) as exc:
            if future.done() and not future.cancelled():
                return future.result()
            cancelled.set()
            future.cancel()
            with start_lock:
                if not started:
                    abandoned = True
                    coro.close()
                    finished.set()
            # Future.cancel() 只表示取消已投递；等待协程的 finally 确实退出。
            if not finished.wait(2.0):
                log.warning("LangChain 取消清理尚未完成；运行中的同步工具可能仍在执行")
            if isinstance(exc, concurrent.futures.TimeoutError):
                raise TimeoutError("LangChain 请求超时，已请求取消") from exc
            raise


# ---------------------------------------------------------------------------
# 台账：一次模型调用 = 一条台账行
# ---------------------------------------------------------------------------
# 台账主键 = (session_id, request_index, backend, retry)。request_index 必须
# **按模型调用**分配 —— 一个回合里模型可能被调用多次（模型调工具 → 工具结果 →
# 再调模型），每次都是一次独立的计费请求。
#
# 轻量后端按「每次 provider HTTP 请求」分配（正确）。标准后端以前按「整个
# astream」分配 —— 一个回合里的多次模型调用共用同一个 request_index，台账按
# 主键折叠（后到覆盖先到），于是**只有最后一次调用的用量留下来，前几次的
# token 被静默丢掉**：工具调用越多，少算得越多。


def _model_call_key(meta: Any) -> Optional[tuple]:
    """从 LangGraph 的 stream metadata 里取「这是第几次模型调用」。

    ``langgraph_step`` 在一次 super-step 内恒定、跨 super-step 递增，而一次
    模型调用恰好对应一个 model super-step（工具节点占另一个 step）。
    拿不到它 → 返回 None，调用方退回「一次 usage 事件 = 一次模型调用」。
    """
    if not meta:
        return None
    try:
        step = meta.get("langgraph_step")
    except Exception:  # noqa: BLE001
        return None
    if step is None:
        return None
    try:
        return ("step", int(step))
    except Exception:  # noqa: BLE001
        return ("step", str(step))


class _ModelCallUsageTracker:
    """把「一个回合里的 N 次模型调用」分别记账。

    同一次模型调用里 provider 重复上报 usage 时共用同一个 request_index ——
    台账按主键折叠（后到覆盖先到），不会被算成两次计费。
    """

    __slots__ = ("_key", "_request_index", "_fallback_seq")

    def __init__(self) -> None:
        self._key: Optional[tuple] = None
        self._request_index: Optional[int] = None
        self._fallback_seq = 0

    def request_index(self, meta: Any) -> int:
        """本次 usage 事件所属模型调用的 request_index（同一次模型调用内恒定）。"""
        key = _model_call_key(meta)
        if key is None:
            # 没有 LangGraph 元数据 → 只能按「一次 usage 事件 = 一次模型调用」
            self._fallback_seq += 1
            key = ("usage-event", self._fallback_seq)
        if key != self._key:
            self._key = key
            self._request_index = next_request_index()
        return self._request_index


class _VisibleModelText:
    """每次模型调用独立过滤思考块，最终清洗使用完整可见原文。"""

    def __init__(self):
        self._filter = ThinkBlockFilter()
        self._key = None
        self.parts = []
        self.emotion = ""

    def end_call(self):
        tail = self._filter.flush()
        self.parts.append(tail)
        self._filter = ThinkBlockFilter()
        self._key = None
        return tail

    def feed(self, chunk, meta):
        key = _model_call_key(meta) or getattr(chunk, "id", None)
        prefix = ""
        if key is not None and self._key is not None and key != self._key:
            prefix = self.end_call()
        if key is not None:
            self._key = key
        text = chunk.content
        if isinstance(text, list):
            text = "".join(p.get("text", "") for p in text if isinstance(p, dict))
        visible = self._filter.feed(text or "")
        self.parts.append(visible)
        return prefix + visible

    def final(self, grounded_texts=()):
        self.end_call()
        from app.modules.voice.character import parse_reply
        raw = "".join(self.parts)
        parsed = parse_reply(raw)
        self.emotion = parsed.emotion.value if parsed.tag_found else ""
        return sanitize_text(parsed.text, grounded_texts=tuple(grounded_texts))


class LangChainAgent:
    """LangChain 1.0+ create_agent 实现的桌宠 Agent。

    所有 LangChain 资源（ChatOpenAI、AsyncSqliteSaver、CompiledStateGraph）
    都跑在一个**持久后台 loop** 里（_PersistentLoop），跨调用不重建。
    避免 asyncio.run() 每次创建新 loop 导致的 "Event loop is closed" 问题。
    """

    # 类级别的持久 loop（懒初始化，避免循环引用）
    _LOOP: Optional["_PersistentLoop"] = None

    @classmethod
    def _get_loop(cls) -> "_PersistentLoop":
        if cls._LOOP is None:
            cls._LOOP = _PersistentLoop()
            cls._LOOP.start()
        return cls._LOOP

    def __init__(
        self,
        llm_cfg: LLMConfig,
        registry: ToolRegistry,
        persona: str = "",
        cfg: Optional[LangChainAgentConfig] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
        thread_id: str = "default",
        cwd: Optional[str] = None,
        extra_docs_paths: Optional[list] = None,
        session_id: Optional[str] = None,
        session_store: Optional[Any] = None,
        skills_dir: Optional[str] = None,
        auto_load_skills: Optional[list] = None,
        memory_store: Optional[Any] = None,
        level_getter: Optional[Callable[[], int]] = None,
    ):
        self.llm_cfg = llm_cfg
        self.registry = registry
        self.persona = persona
        self.cfg = cfg or LangChainAgentConfig()
        # 工具解锁:返回当前桌宠等级 int,LLM 工具列表按等级过滤,未解锁拦截
        self.level_getter = level_getter
        self.cancel_check = cancel_check
        # 长期记忆（记忆 sidecar 客户端），跨 session 共享；注入时调 memory.system_block()
        self.memory_store = memory_store
        self.include_memory = True
        self.desktop_request = None
        # 会话绑定：优先用 session_id 从 session_store 拿 thread_id
        self._session_id: Optional[str] = session_id
        self._session_store = session_store
        if session_id is not None:
            info = (session_store.get(session_id)
                    if session_store is not None else None)
            if info is not None:
                # store 里真实存在的会话 → 用它登记的 thread_id
                # （checkpoint 才落在同一条线上）
                self.thread_id = info.thread_id
            elif session_store is None:
                raise ValueError("session_id given without session_store")
            elif session_id.startswith(_DERIVED_SESSION_PREFIX):
                # 派生 session_id（"char:<人设>:main"）本来就不在 store 里 ——
                # 直接把它当 thread_id：切人设 = 换 session_id = 换 checkpoint 分文件。
                # 注意别把 store 查询整个绕开：真·未知 session_id 必须照旧报错。
                self.thread_id = session_id
            else:
                raise ValueError(
                    f"SessionStore: session_id={session_id!r} not found"
                )
        else:
            self.thread_id = thread_id
        # 项目级指令：从 cwd 向上找 AGENTS.md / CLAUDE.md + 主程序注入的 extra_paths
        # 加载结果进共享层（app/agents/prompt_layer.build_dynamic_block）
        # 这里仍然负责「从哪儿读」—— 两个后端必须读到**同一份**内容。
        self._cwd = cwd
        self._extra_docs_paths: list = list(extra_docs_paths or [])
        # 缓存最近一次加载的项目指令 / skills（测试与调试要看这两个属性）
        self._cached_project_docs: str = ""
        self._skills_dir = skills_dir
        self._auto_load_skills: list = list(auto_load_skills or [])
        self._cached_skills: str = ""
        self._agent: Optional[Any] = None
        # 当前 agent 里烘进去的「记忆块指纹」—— 变了才重建 agent
        self._agent_memory_sig: Optional[str] = None
        self._middlewares: Optional[list] = None  # 给测试/调试用
        # RiskyToolConfirm 控制器：立刻建好，UI 在 agent 构建前可订阅回调
        try:
            from app.agents.prompting.hallucination_guard import RiskyToolConfirm
            self._confirm_ctrl: Optional[RiskyToolConfirm] = RiskyToolConfirm()
        except Exception as e:  # noqa: BLE001
            log.warning("RiskyToolConfirm 初始化失败: %s", e)
            self._confirm_ctrl = None
        self._checkpointer_cm: Optional[Any] = None
        self._checkpointer: Optional[Any] = None
        self._model: Optional[Any] = None
        # 启动持久 loop（懒初始化）。失败时清掉类级 _LOOP
        try:
            self._get_loop()
        except Exception:
            LangChainAgent._LOOP = None
            raise

        # 装上 Task 工具的 subagent factory，让主 agent 能派生子 agent
        try:
            from app.agents.tools import _subagent
            self._subagent_factory = self._make_subagent_factory()
            _subagent.set_subagent_factory(self._subagent_factory, self.registry)
        except Exception as e:  # noqa: BLE001
            log.warning("Task 工具 subagent factory 装失败: %s", e)

    def _build_subagent_registry(self) -> ToolRegistry:
        """给子 agent 一个「安全」工具集：继承主 agent 的工具，去掉 Task 和高风险工具。

        返回新的 ToolRegistry（不修改 self.registry）。

        主注册表 seal 过（生产）→ 子注册表**也 seal**。
        不 seal 的话子注册表走「快照兜底」分支，执行期白名单对它**不生效**：
        主 agent 被白名单挡掉的工具，Task 派出去的子 agent 照样能调
        （白名单从子任务这条路上被绕过）。seal 之后，yaml 的 tool_allowlist
        对子 agent 同样生效：没登记的工具既不下发、也执行不了。
        """
        from app.agents.prompting.hallucination_guard import _RISKY_TOOLS
        sub_reg = ToolRegistry()
        try:
            for name, tool in self.registry._tools.items():
                if name == "Task":
                    continue   # 禁止递归
                if name in _RISKY_TOOLS:
                    continue   # 危险工具子 agent 不该有
                sub_reg.register(tool)
        except Exception as e:  # noqa: BLE001
            log.warning("_build_subagent_registry 失败,降级空 registry: %s", e)
        if getattr(self.registry, "_sealed", False):
            sub_reg.seal_baseline()
        return sub_reg

    def _make_subagent_factory(self):
        """构造 Task 工具用的 subagent factory。

        Factory 收到 (task_str, kwargs),开一个新 LangChainAgent,跑一次完整
        对话,把所有 text 拼起来返回。
        同步工具在线程池中调用；协程投递到持久 loop，继承请求预算和上下文。
        """
        import uuid as _uuid

        parent_self = self

        def factory(task_str: str, kwargs: dict) -> str:
            from app.agents.runtime.request_budget import RequestBudget, current_request_budget, current_request_cancel
            cancel = current_request_cancel.get() or parent_self.cancel_check
            budget = current_request_budget.get()
            if cancel and cancel():
                return "错误：用户已取消子任务。"
            if budget is not None and (budget.remaining <= 0 or budget.requests >= budget.max_requests):
                return "错误：本轮模型请求预算已用尽。"
            sub = LangChainAgent(
                llm_cfg=parent_self.llm_cfg,
                registry=parent_self._build_subagent_registry(),
                persona=parent_self.persona,
                cfg=parent_self.cfg,
                thread_id=f"sub-{_uuid.uuid4().hex[:10]}",
                cwd=parent_self._cwd,
                extra_docs_paths=parent_self._extra_docs_paths,
                # 子 agent 跟主 agent 同一个等级：否则 level_getter 缺省 = Lv.10，
                # 主 agent 按等级裁过的工具集，子 agent 全都能调（等级闸同样漏）。
                level_getter=parent_self.level_getter,
                cancel_check=cancel,
            )
            from app.agents.runtime.events import RunContext, current_run_context, current_event_sink
            parent = current_run_context.get()
            rid = _uuid.uuid4().hex
            child_context = RunContext(rid, parent.root_run_id if parent else rid,
                                       sub.thread_id, budget or RequestBudget(), origin="subagent",
                                       parent_run_id=parent.run_id if parent else "isolated",
                                       snapshot=parent.snapshot if parent else getattr(parent_self, "_companion_state", None))
            sink = current_event_sink.get()
            final = {}
            def event(ev):
                if ev.kind == "completed":
                    final.update(ev.payload)
                if sink and ev.kind in ("tool", "meta", "confirmation"):
                    sink(ev)
            try:
                sub.run_sync_streaming([{"role": "user", "content": task_str}],
                                       context=child_context, cancel_check=cancel,
                                       on_event=event, timeout=budget.remaining if budget else 300)
                if final.get("status") == "cancelled":
                    return "错误：用户已取消子任务。"
                if final.get("status") in ("provider_error", "failure", "blocked_by_policy", "unknown"):
                    return f"错误：子任务未完成（{final.get('status')}）。"
                return final.get("text", "")
            except TimeoutError:
                return "错误：子任务超时，已请求取消。"
            except Exception as exc:
                log.exception("子任务失败")
                return f"错误：子任务失败：{exc}"
            finally:
                sub.close()

        return factory

    def _build_model(self):
        from app.agents.llm.provider import create_model
        return create_model(self.llm_cfg)

    async def _build_checkpointer(self):
        """构建 AsyncSqliteSaver 实例（已 aenter，可直接给 create_agent 用）。

        这个 await 必须在持久 loop 里跑，所以 _ensure_agent 整体必须通过 run_sync
        在后台 loop 里执行。
        """
        if not self.cfg.enable_checkpointer:
            return None
        Path(self.cfg.checkpoint_db).parent.mkdir(parents=True, exist_ok=True)
        # 延迟 import：langgraph.checkpoint.sqlite.aio 见文件头说明
        try:
            from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
        except ImportError as e:  # pragma: no cover
            raise ImportError("langgraph-checkpoint-sqlite 未安装") from e
        # AsyncSqliteSaver.from_conn_string 是 @asynccontextmanager
        self._checkpointer_cm = AsyncSqliteSaver.from_conn_string(self.cfg.checkpoint_db)
        self._checkpointer = await self._checkpointer_cm.__aenter__()
        return self._checkpointer

    async def _release_checkpointer(self) -> None:
        """先移交所有权再等待关闭，避免并发调用重复退出异步上下文。"""
        cm, self._checkpointer_cm = self._checkpointer_cm, None
        self._checkpointer = None
        if cm is not None:
            try:
                await cm.__aexit__(None, None, None)
            except Exception:  # noqa: BLE001
                log.exception("AsyncSqliteSaver close failed")

        # 保留 _model 不变（不再重建 → 后续 _ensure_agent 走 fast-path 复用）
        self._agent = None
        # agent 没了，记忆块指纹也一并清掉（下次必然重建）
        self._agent_memory_sig = None

    async def _prune_bloated_checkpoint(self, max_bytes: int = 512 * 1024) -> None:
        """清掉「历史遗留」的臃肿 checkpoint 行。

        背景：老实现每轮都把完整本地 history 塞进 graph，而 add_messages 是
        追加语义 → 同一段历史被一遍遍写进 checkpoint。
        实测 data/langchain_checkpoints.db 涨到 **275 MB**（510 条 checkpoint，
        单条最大 1.26 MB / 4,393 条消息，同一句「帮我锁屏」重复 213 次）。

        现在改成 RemoveMessage 覆盖式写入（见 _checkpoint_input），新写的
        checkpoint 很小。但**历史遗留的那些大行还在**（saver 每次 aput 是
        插新行，不是覆盖旧行），所以这里在构建 agent 时检查一下：
        本 thread 最新一条 checkpoint 超过 max_bytes 就把本 thread 的历史行清掉。

        清掉是安全的 —— 下一轮会用本地 history 把状态重新种回去
        （_checkpoint_input 里带 RemoveMessage，状态本来就是覆盖式的）。
        """
        if self._checkpointer is None or not self.thread_id:
            return
        cfg = {"configurable": {"thread_id": self.thread_id}}
        try:
            tup = await self._checkpointer.aget_tuple(cfg)
        except Exception as e:  # noqa: BLE001
            log.debug("读 checkpoint 失败，跳过清理: %s", e)
            return
        if tup is None:
            return
        try:
            blob = getattr(tup, "checkpoint", None)
            size = (len(blob) if isinstance(blob, (bytes, bytearray))
                    else len(self._checkpointer.serde.dumps_typed(blob)[1]))
            if not size:
                return
            if size <= max_bytes:
                return
            # Interrupts must survive maintenance until confirmation/resume.
            if any(w[1] == "__interrupt__" for w in (tup.pending_writes or [])):
                return
            saver = self._checkpointer
            if hasattr(saver, "conn"):
                async with saver.lock, saver.conn.execute(
                        "SELECT 1 FROM writes WHERE thread_id=? AND channel='__interrupt__' LIMIT 1",
                        (self.thread_id,)) as cur:
                    if await cur.fetchone():
                        return
            await self._checkpointer.adelete_thread(self.thread_id)
            log.info(
                "LangChainAgent: thread=%s 的 checkpoint 过大（%d 字节），"
                "已清理历史行（下一轮会用本地 history 重新种状态）",
                self.thread_id, size,
            )
        except Exception as e:  # noqa: BLE001
            log.warning("清理臃肿 checkpoint 失败: %s", e)

    async def aclose(self) -> None:
        if not hasattr(self, "_run_lock"):
            self._run_lock = asyncio.Lock()
        async with self._run_lock:
            self.set_companion_state(None)
            await self._release_checkpointer()
            model, self._model = self._model, None
            if model is not None:
                from app.agents.llm.provider import close_model
                await close_model(model)

    def close(self) -> None:
        self._get_loop().run_coro(self.aclose(), timeout=10)

    # -------------------- 高风险工具 confirm(HITL) --------------------
    def confirm_tool_call(self, tool_call_id: str) -> None:
        """主程序 / UI 在确认弹窗点「确认」后调用。

        把该 tool_call_id 加进确认集合。后续该 ID 的重试会直接放行
        (无需走 __confirmed=True 协议)。
        """
        if self._confirm_ctrl is not None:
            try:
                self._confirm_ctrl.confirm(tool_call_id)
            except Exception as e:  # noqa: BLE001
                log.warning("confirm_tool_call 失败: %s", e)

    def reject_tool_call(self, tool_call_id: str) -> None:
        """主程序 / UI 拒绝后调用 —— 该 ID 永远不通过。"""
        if self._confirm_ctrl is not None:
            try:
                self._confirm_ctrl.reject(tool_call_id)
            except Exception as e:  # noqa: BLE001
                log.warning("reject_tool_call 失败: %s", e)

    def on_confirm_needed(self, callback) -> None:
        """注册一个拦截回调 callback(tool_call_id, tool_name, args)。

        触发时机:每次高风险工具被拦截(任何 astream 轮次里都可能触发)。
        主程序通常在这里弹 confirm dialog,等用户点完按钮再调用 confirm_tool_call
        / reject_tool_call 推进 agent。
        """
        if self._confirm_ctrl is not None:
            try:
                self._confirm_ctrl.on_blocked(callback)
            except Exception as e:  # noqa: BLE001
                log.warning("on_confirm_needed 失败: %s", e)

    # -------------------- Session 同步 --------------------
    def touch_session(self, *, message_count: Optional[int] = None,
                      title: Optional[str] = None) -> bool:
        """更新当前 session 的 last_used_at(可选同步 message_count / title)。

        主程序每完成一轮对话就调一次,让「会话列表」按最近活跃度排序。
        """
        if self._session_store is None or self._session_id is None:
            return False
        try:
            return self._session_store.touch(
                self._session_id, message_count=message_count, title=title,
            )
        except Exception as e:  # noqa: BLE001
            log.warning("touch_session 失败: %s", e)
            return False

    async def _ensure_agent(self) -> None:
        """异步构建 agent（model + tools + checkpointer）。首次调用时构建，后续复用。

        每个模型拥有独立连接；只重建图时保留模型，整轮关闭时统一释放。

        agent 只构建一次 ⇒ 记忆块被烘死在 system prompt 里
        会话中写入的新事实永远看不见。现在按**记忆块指纹**判断要不要重建：
          · 记忆没变 → 直接复用现有 agent（不重建，编译好的图 + checkpointer 状态都留着）
          · 记忆变了 → 重建 agent，把新的记忆块烘进去
        """
        # 记忆通道搬家：记忆块**不再**进 system prompt（它在易变
        # 通道，每轮按 query 变）⇒ 指纹必须**恒定**，否则每轮都会重建 agent
        # （编译好的图 + checkpointer 状态每轮丢掉）。记忆内容对 agent
        # 完全不可见 ⇒ 指纹恒定 ⇒ agent 只建一次。
        mem_sig = self._memory_signature()
        if self._agent is not None and (self._agent_memory_sig is None
                                       or mem_sig == self._agent_memory_sig):
            # 记忆没变 —— 不重建（重建会丢掉编译好的图和 checkpointer 状态）
            # _agent_memory_sig 为 None = 这个 agent **不是我们建的**
            # （外部注入的替身 / 测试假图）—— 尊重调用方，别偷偷换掉。
            return
        if self._model is None:
            self._model = self._build_model()
        tools = convert_tools_for_level(self.registry, self._current_level())
        if self._checkpointer is None and self.cfg.enable_checkpointer:
            await self._build_checkpointer()
        checkpointer = self._checkpointer
        # 历史遗留的臃肿 checkpoint 清理（详见 _prune_bloated_checkpoint）
        await self._prune_bloated_checkpoint()

        # 抗幻觉 middleware（dynamic_prompt + risky tool logger + confirm interceptor）
        try:
            from app.agents.prompting.hallucination_guard import build_hallucination_middlewares
            std_mws, _new_ctrl = build_hallucination_middlewares()
            # _new_ctrl 是 build 临时构造的，丢弃。confirm 中间件单独用
            # self._confirm_ctrl.as_middleware() 生成，跨 astream 的 confirm/reject 状态持续生效
            middlewares = list(std_mws)
            if self._confirm_ctrl is not None:
                middlewares.append(self._confirm_ctrl.as_middleware())
            # **整轮工具预算**（预算在 standard 路径上也生效）
            # 工具是 LangGraph 的 ToolNode 内部调的，只能用 middleware 拦。
            try:
                from app.agents.runtime.tool_budget_middleware import ToolPhaseBudget
                self._tool_budget = ToolPhaseBudget()
                middlewares.append(self._tool_budget.as_middleware())
            except Exception as e:  # noqa: BLE001
                raise RuntimeError("工具预算中间件初始化失败") from e
        except Exception as e:  # noqa: BLE001
            raise RuntimeError("工具权限中间件初始化失败，已停止执行") from e

        from app.agents.runtime.request_budget import model_budget_middleware
        middlewares.append(model_budget_middleware())
        from app.agents.prompting.intent import intent_middleware
        middlewares.append(intent_middleware())

        # 最终 system 字符串由**共享层**拼（app/agents/prompting/prompt_layer.py）
        # 提示词与无工具生成使用同一公共层。
        #   人设 + 会话上下文（SKILL / 长期记忆 / 可用工具列表）= self.persona
        #   项目文档 / skills / 风格指南 / 工具手册 / 常量段 = 共享层
        #   防幻觉基线 + confirm 协议：共享层拼一次，grounding middleware 只做幂等透传
        #   （当前时间**不在** system prompt 里 —— 见 run() 里的说明）
        base_sp = self.assemble_system_prompt()

        # 延迟 import：langchain.agents 实测 1.00 s（见文件头说明）。
        # 先看模块属性（测试可能用 mock.patch 替换过），没有再走 __getattr__ 懒加载。
        create_agent = globals().get("create_agent")
        if create_agent is None:
            create_agent = __getattr__("create_agent")
        self._agent = create_agent(
            model=self._model,
            tools=tools,
            system_prompt=base_sp,
            checkpointer=checkpointer,
            middleware=middlewares,
        )
        # 记住这次烘进去的记忆块指纹（下次变了才重建）
        self._agent_memory_sig = mem_sig
        # 把中间件列表挂在 agent 上,供测试 / 调试取用。
        # CompiledStateGraph 不暴露 .middleware,所以我们手动留一份。
        self._middlewares = middlewares
        log.info("LangChainAgent ready: tools=%d, checkpointer=%s, middlewares=%d",
                 len(tools), "on" if checkpointer else "off", len(middlewares))

    @staticmethod
    def _to_lc_history(messages: list[dict]) -> list:
        """把 [{role, content}, ...] 转成 LangChain messages（跳过 system——已经作为 system_prompt）。"""
        out = []
        for m in messages:
            role = m.get("role")
            content = m.get("content", "")
            if role == "user":
                out.append(HumanMessage(content=content))
            elif role == "assistant":
                out.append(AIMessage(content=content))
            # system / tool: 跳过
        return out

    @staticmethod
    def _checkpoint_input(lc_msgs: list) -> list:
        """构造喂给 graph 的 messages：**先清空** checkpoint 里的旧消息，再放本轮要留的。

        为什么不能直接把完整历史塞进去：
        LangGraph 的 add_messages reducer 是**追加**语义 —— 传进去的消息会接到
        checkpoint 状态后面。原来每轮都把完整本地 history 塞进去，于是同一段历史
        被一遍遍写进 checkpoint：
          - data/langchain_checkpoints.db 实测涨到 275 MB（510 条 checkpoint）
          - 单条 checkpoint 4,393 条消息，同一句「帮我锁屏」重复 213 次
          - 模型每轮都要重读这堆重复内容（上下文窗口被撑爆）

        现在用 RemoveMessage(REMOVE_ALL_MESSAGES) 先把 checkpoint 的消息清空，
        再放本轮真正要保留的（= 已被 _trim_history 裁过的本地历史 + 本轮新增）：
          - 模型看到的上下文 = 本地裁剪后的历史，和设计意图一致（不再是重复膨胀版）
          - checkpoint 大小有界，不会随轮数无限增长
          - 每轮写入量恒定，不再 O(n²)

        RemoveMessage 是 langchain>=1.0 / langgraph 的标准做法：
        add_messages 遇到它会清空已有消息，后续消息照常追加。
        """
        try:
            # 延迟 import：langgraph.graph.message（见文件头说明）
            from langgraph.graph.message import REMOVE_ALL_MESSAGES
            return [RemoveMessage(id=REMOVE_ALL_MESSAGES), *lc_msgs]
        except Exception as e:  # noqa: BLE001
            log.warning("构造 checkpoint 输入失败，退回追加模式: %s", e)
            return lc_msgs



    async def run(self, messages, cancel_check=None):
        from app.agents.prompting.intent import (current_action_intent, current_user_text, previous_user_text,
                                                 detect_action_intent, count_request_actions, linked_desktop_task)
        from app.agents.prompting.prompt_layer import is_dynamic_context
        from app.agents.runtime.project_graph import is_project_request, run_project
        from app.agents.runtime.events import current_run_context
        turns = (m for m in reversed(messages) if m.get("role") == "user")
        text = next(turns, {}).get("content", "")
        # 聊天窗口在本轮原话之前插入当前时间与状态，角色同样是 user。
        previous = next((m.get("content", "") for m in turns if not is_dynamic_context(m)
                         and not (isinstance(m.get("content"), str) and m["content"].startswith("[系统提醒]"))), "")
        previous = previous if isinstance(previous, str) and len(previous) <= 320 else ""
        context = current_run_context.get()
        project = (self.cfg.project_orchestration and is_project_request(text)
                   and not (context and (context.parent_run_id or context.origin != "user")))
        # 只向本轮执行校验提供解析后的指令，原消息、历史与会话记录不变。
        direct = None
        resolver = getattr(self, "desktop_request", None)
        if (resolver and not project and context and context.interactive and isinstance(text, str)
                and self.registry.get("desktop_control") in self.registry.tools_for_level(self._current_level())):
            direct = resolver(text)
            if direct:
                text = direct[0]
        intent = None
        if not project and isinstance(text, str) and (count_request_actions(text) <= 1 or linked_desktop_task(text)):
            intent = detect_action_intent(text, previous=previous)
        token = current_action_intent.set(intent)
        prev_token = previous_user_text.set(previous)
        user_token = current_user_text.set(text if isinstance(text, str) else "")
        try:
            async with self._request_session(cancel_check):
                from app.modules.chat.sticker_policy import sticker_turn
                with sticker_turn(self.thread_id, text, user=not project and not (context and
                        (context.parent_run_id or context.origin != "user"))):
                    if direct:
                        iterator = self._run_desktop_step(direct[1])
                    else:
                        iterator = run_project(self, messages, cancel_check) if project else self._run(messages, cancel_check=cancel_check)
                    async with aclosing(iterator) as stream:
                        async for event in stream:
                            yield event
        finally:
            previous_user_text.reset(prev_token)
            current_user_text.reset(user_token)
            current_action_intent.reset(token)

    async def _run_desktop_step(self, step):
        """单一明确步骤也必须通过原确认中间件、注册表、预算和工具执行器。"""
        import json
        import uuid
        from langgraph.prebuilt.tool_node import ToolCallRequest

        name = "desktop_control"
        call_id = uuid.uuid4().hex
        args = {"steps": [step]}
        tool = _internal_tool_to_langchain(self.registry.get(name), self.registry)
        request = ToolCallRequest(tool=tool, tool_call={
            "type": "tool_call", "id": call_id, "name": name, "args": args,
        }, state={}, runtime=None)

        async def invoke(checked):
            return await tool.ainvoke(checked.tool_call)

        gate = self._confirm_ctrl.as_middleware()
        reply = await gate.awrap_tool_call(request, invoke)
        if reply.artifact:
            result = reply.artifact
            message = reply.content.removeprefix("失败：")
        else:
            result = json.loads(reply.content)
            message = result["message"]
        yield ("tool", name, json.dumps(args, ensure_ascii=False), message, result["status"],
               {"tool_call_id": call_id, "error_code": result.get("error_code", "")})
        yield ("done", message, {})

    @asynccontextmanager
    async def _request_session(self, cancel_check=None):
        """Serialize execution and planning, sharing budget and retention policy."""
        if not hasattr(self, "_run_lock"):
            self._run_lock = asyncio.Lock()
        async with self._run_lock:
            from app.agents.runtime.request_budget import RequestBudget, current_request_budget, current_request_cancel
            from app.agents.tools._subagent import current_subagent_factory
            from app.agents.runtime.events import RunContext, current_run_context
            import uuid
            budget = current_request_budget.get() or RequestBudget.from_config(self.cfg)
            budget.apply_policy(getattr(self, "_companion_state", None), self.cfg)
            context_token = None
            if current_run_context.get() is None:
                rid = uuid.uuid4().hex
                context_token = current_run_context.set(RunContext(rid, rid, self.thread_id, budget,
                    snapshot=getattr(self, "_companion_state", None)))
            token = current_request_budget.set(budget)
            factory_token = current_subagent_factory.set(getattr(self, "_subagent_factory", None))
            upstream_cancel = current_request_cancel.get()
            requested_cancel = cancel_check or self.cancel_check
            cancelled = threading.Event()
            cancel_token = current_request_cancel.set(lambda:
                cancelled.is_set() or budget.remaining <= 0
                or bool(upstream_cancel and upstream_cancel())
                or bool(requested_cancel and requested_cancel()))
            try:
                # 项目图中的多个执行节点属于同一轮，不能按节点清零字符预算。
                tool_budget = getattr(self, "_tool_budget", None)
                if tool_budget is not None:
                    tool_budget.reset()
                yield
            finally:
                cancelled.set()
                current_run_context.get().desktop_task_authorization.revoke()
                current_request_cancel.reset(cancel_token)
                current_subagent_factory.reset(factory_token)
                current_request_budget.reset(token)
                if context_token is not None:
                    current_run_context.reset(context_token)
                saver = self._checkpointer
                if saver is not None and hasattr(saver, "conn"):
                    from app.agents.runtime.checkpoint_maintenance import retain_checkpoints
                    try:
                        await retain_checkpoints(
                            saver, self.thread_id, keep=self.cfg.checkpoint_keep,
                            max_bytes=self.cfg.checkpoint_max_bytes)
                    except Exception:
                        log.exception("checkpoint retention failed")

    async def _run(
        self,
        messages: list[dict],
        cancel_check: Optional[Callable[[], bool]] = None,
        *, recall_query: str | None = None,
    ) -> AsyncIterator[tuple]:
        """事件协议。

        生命周期：
            await _ensure_agent() —— 构建 model + tools + checkpointer
            astream —— 流式产出 text/tool 事件
            yield done —— 全部结束
            finally —— await _release_checkpointer() 关闭 SQLite 连接

        含「checkpoint 救援」：报 2013 'tool call result does not follow tool call' 时，
        清掉本 thread 的 checkpoint 后重试一次。
        """
        await self._ensure_agent()
        cancel = cancel_check or self.cancel_check
        from app.core.file_scan import cancel_check as scan_cancel
        scan_cancel.set(cancel)

        # 本轮易变上下文（当前时间 / 桌宠实时状态）作为**独立的 user 消息**
        # 插在主人本轮发言前面。**不能**进 system prompt —— system message
        # 落在 MiniMax 的前缀缓存（最长公共前缀）块里，块里每轮变一次（时间戳！）
        # 整块作废（实测缓存命中率 98.9% → 1.5%）。
        # chat_window 已经插过的话这里是幂等 no-op；直接调 LangChainAgent 的
        # 路径（例如 task 子 agent）由这里兜底补上时间。
        from app.agents.prompting.prompt_layer import inject_dynamic_context, is_dynamic_context
        if getattr(self, "_companion_state", None) is not None:
            messages = [m for m in messages if not is_dynamic_context(m)]
        # 本轮主人说的话 = 召回长期记忆的 query（易变通道里带上「你记得的事」）
        query = ""
        for m in reversed(messages or []):
            role = (m.get("role") if isinstance(m, dict)
                    else getattr(m, "role", ""))
            if role == "user":
                content = (m.get("content") if isinstance(m, dict)
                           else getattr(m, "content", ""))
                query = content if isinstance(content, str) else ""
                break
        dynamic = None
        if not getattr(self, "include_memory", True):
            from app.agents.prompting.prompt_layer import build_turn_context
            dynamic = build_turn_context(state=getattr(self, "_companion_state", None), include_memory=False)
        messages = inject_dynamic_context(
            messages, context=dynamic, state=getattr(self, "_companion_state", None),
            query=query if recall_query is None else recall_query)

        history = self._to_lc_history(messages[:-1] if messages else [])
        last_user = ""
        if messages and messages[-1].get("role") == "user":
            last_user = messages[-1]["content"]

        # 把注入的工具序列插在 user 消息前面，模拟 LLM 之前调过工具
        lc_msgs: list = [*history]
        lc_msgs.append(HumanMessage(content=last_user))

        input_payload: dict[str, Any] = {"messages": self._checkpoint_input(lc_msgs)}
        from app.agents.runtime.request_budget import current_request_budget
        budget = current_request_budget.get()
        # LangGraph 默认 25 个节点步会先于合法的请求额度耗尽；每轮模型/工具约两步。
        config = {"configurable": {"thread_id": self.thread_id},
                  "recursion_limit": max(25, 4 * (budget.max_requests if budget else self.cfg.max_model_requests) + 8)}

        try:
            # 最多重试一次：清 ckpt → 重跑
            recovered = False
            for attempt in range(2):
                did_recover = False
                async with aclosing(self._astream_with_retry(
                    input_payload, config, cancel, recovered_after_retry=recovered,
                )) as stream:
                    async for ev in stream:
                        yield ev
                        if ev[0] == "_recovered_retry":
                            # 清掉 ckpt 后请求再调一次，清在事件触发时已完成
                            did_recover = True
                if not did_recover:
                    break
                # 已经触发重试：把 recovered 标 True
                recovered = True
            # 任务级 outcome：走完所有 yield 没异常 → success
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            from app.agents.runtime.request_budget import RequestBudgetExceeded
            if isinstance(e, RequestBudgetExceeded):
                yield ("budget_exhausted", str(e))
                return
            log.exception("LangChainAgent 失败")
            yield ("error", str(e))

    # -------------------- 桌宠状态反馈闭环接入 --------------------
    # 执行只消费冻结快照；结果由应用聊天服务归约并交给主线程结算。

    def set_persona(self, persona: str) -> str:
        """运行时换人设：更新 self.persona + 让已编译的 agent 失效。

        standard 后端的 system prompt 是**烘进编译后的图**里的
        （create_agent(system_prompt=...)），所以换人设必须让 agent 失效，
        下一轮 _ensure_agent() 会按新人设重建。checkpointer 不动 ⇒
        聊天历史（LangGraph checkpoint）不丢。

        返回按新人设拼好的 system prompt。
        """
        self.persona = persona or ""
        self._agent = None      # 强制下一轮重建（system prompt 变了）
        return self.assemble_system_prompt()

    def assemble_system_prompt(self, persona: str | None = None) -> str:
        """standard 后端的 system prompt 组装路径（唯一入口）。

        复用公共提示词层，稳定信息进入 system，每轮状态和时间走动态上下文。

        - persona: 人设（+ 上游注入的会话上下文：SKILL / 可用工具列表）
        - 项目文档 / skills：走**本 agent 自己的**路径与 store
          （cwd / extra_docs_paths / skills_dir / auto_load_skills），
          跟 HEAD 的行为一致 —— 共享层负责「拼在哪、什么顺序」。

        ⚠️ **长期记忆块不在 system prompt 里**（记忆通道搬家）
        记忆块按**本轮 query** 召回 ⇒ 每轮都变。放 system prompt 会打掉
        MiniMax 的前缀缓存（最长公共前缀）（98.9% → 1.5%），也会让
        agent 指纹每轮变（每轮重建 agent，编译好的图 + checkpointer
        状态全丢）。它现在走**易变通道**：build_turn_context(query=...) →
        独立的 user 消息（见 inject_dynamic_context）。
        """
        if persona is None:
            persona = self.persona or "你是一个有用的桌面助手。"
        return build_system_prompt(
            persona=persona,
            style_guide=load_style_guide(),
            tool_handbook=build_tool_handbook(
                registry=self.registry, level=self._current_level()),
            dynamic=build_dynamic_block(
                project_docs=self._load_project_docs(),
                skills=self._load_skills(),
            ),
        )

    def _load_project_docs(self) -> str:
        """项目级指令（AGENTS.md / CLAUDE.md）+ 额外注入的指令文件。

        没给 cwd 时从**项目根**往上找。
        """
        try:
            from app.agents.prompting.project_docs import load_project_docs
            from app.agents.prompting.prompt_layer import app_root
            self._cached_project_docs = load_project_docs(
                cwd=self._cwd or app_root(),
                extra_paths=self._extra_docs_paths,
            )
        except Exception as e:  # noqa: BLE001
            log.warning("ProjectDocs 加载失败,降级无项目指令: %s", e)
            self._cached_project_docs = ""
        return self._cached_project_docs

    def _load_skills(self) -> str:
        """skills 目录里的行为说明（没给 skills_dir → 项目根 / skills）。

        **只注入显式点名的 skill**（auto_load_skills）。
        以前这里是 [self._auto_load_skills or None] —— 而 load_skills 的
        names=None 语义是「把目录下**全部** skill 都加载」。auto_load_skills
        为空（默认值）时也就跟着变成「全开」：skills/poem.md（任何问题都用
        七言绝句回答）被塞进 system prompt，把人设整个劫持了，模型还把
        max_tokens 预算全花在写诗上，主人看得见的回复被截成空。
        现在：空列表 ⇒ 一个都不注入；显式列出来的照旧注入。
        """
        try:
            from app.agents.prompting.skills import load_skills
            from app.agents.prompting.prompt_layer import app_root
            skills_dir = self._skills_dir or (app_root() / "skills")
            if not Path(skills_dir).is_dir():
                self._cached_skills = ""
            else:
                self._cached_skills = load_skills(
                    skills_dir, list(self._auto_load_skills),
                )
        except Exception as e:  # noqa: BLE001
            log.warning("Skills 加载失败,降级无 skills: %s", e)
            self._cached_skills = ""
        return self._cached_skills

    def _memory_signature(self) -> str:
        """记忆库指纹（**恒定**：不随召回内容变）。

        记忆通道搬家：记忆块不再进 system prompt ⇒ 记忆内容
        对 agent 不可见 ⇒ 指纹恒定 ⇒ agent 只构建一次（不因写记忆而重建）。
        """
        return "memory-in-volatile-channel"

    def _memory_block(self, query: str = "") -> str:
        """长期记忆块：本 agent 的 memory_store 优先；没有就回落会话默认。

        query: 本轮主人说的话（按这句话召回）。记忆块走**易变通道**
        （inject_dynamic_context → 独立 user 消息），不进 system prompt。
        """
        if self.memory_store is not None:
            try:
                if hasattr(self.memory_store, "system_block"):
                    return self.memory_store.system_block(query) or ""
                return ""
            except Exception as e:  # noqa: BLE001
                log.warning("memory_store.system_block 失败,跳过: %s", e)
                return ""
        from app.agents.prompting.prompt_layer import get_memory_block
        return get_memory_block(query)

    def _current_level(self) -> int:
        """读当前桌宠等级,无 level_getter 时按 Lv10 处理 (全部可见)。"""
        from app.agents.runtime.events import current_run_context
        ctx = current_run_context.get()
        if ctx and ctx.snapshot:
            return ctx.snapshot.level
        if self.level_getter is None:
            return 10
        try:
            lvl = int(self.level_getter())
        except Exception:  # noqa: BLE001
            return 10
        return max(1, min(10, lvl))

    def set_companion_state(self, pet_state: "Optional[Any]") -> None:
        """注入 / 解除桌宠 PetState。

        同步给 RiskyToolConfirm 和 _companion_registry，
        pet_state=None 解除同步（主线程关闭 / 测试 cleanup）。
        """
        from app.modules.pet.feedback import StateSnapshot
        pet_state = StateSnapshot.from_state(pet_state) if pet_state is not None else None
        self._companion_state = pet_state
        # 同步给 RiskyToolConfirm（中间件查表路径）
        if getattr(self, "_confirm_ctrl", None) is not None:
            try:
                self._confirm_ctrl.set_companion_state(pet_state)
            except Exception as e:  # noqa: BLE001
                log.warning("LangChainAgent.set_companion_state 同步 _confirm_ctrl 失败: %s", e)
        try:
            from app.agents.memory._companion_registry import (
                set_state_for_thread, clear_state_for_thread,
            )
            if pet_state is None:
                clear_state_for_thread(self.thread_id)
            else:
                set_state_for_thread(self.thread_id, pet_state)
        except Exception as e:  # noqa: BLE001
            log.warning("LangChainAgent.set_companion_state 写 registry 失败: %s", e)

    # -------------------- Plan mode --------------------
    # /plan <request> 走这个方法。语义：
    #   - 跟 run() 用同一个 agent、同一个 thread（共享 checkpoint）
    #   - 但追加「只能输出 markdown 计划、不能调任何工具」指令
    #   - 和 run() 一样覆盖播种本地历史，避免重复追加
    # 事件协议跟 run() 一致：("text", chunk), ("done", final), ("error", ...)。
    #
    # 设计：直接在最后一条 user 上挂 plan-mode 提示，不另建 agent / 不用不同
    # system_prompt，避免 plan 上下文跟执行上下文分裂。
    # 计划输出走同 thread 的 checkpoint，用 config["metadata"] 标记 plan-mode。

    _PLAN_MODE_PROMPT = (
        "\n\n[系统:你现在处于 plan mode(规划模式)。请遵守:]\n"
        "1. 不要调用任何工具。只输出一份 markdown 格式的执行计划。\n"
        "2. 计划结构:\n"
        "   - 简要复述主人的诉求\n"
        "   - 编号列出每一步(标题 + 一句话说明预期产出)\n"
        "   - 标注每步会用到的工具 / 信息\n"
        "   - 标注潜在风险或主人需要决策的岔路口\n"
        "3. 不要执行、不要「为确认而预演」、不要「询问要不要这样做」。\n"
        "4. 计划末尾写明「是否需要主人确认?」—— 默认需要。\n"
    )

    async def plan(
        self,
        messages: list[dict],
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> AsyncIterator[tuple]:
        from app.agents.tools._core import tools_execution_disabled
        token = tools_execution_disabled.set(True)
        try:
            async with self._request_session(cancel_check):
                async with aclosing(self._plan(messages, cancel_check=cancel_check)) as stream:
                    async for event in stream:
                        yield event
        finally:
            tools_execution_disabled.reset(token)

    async def _plan(
        self,
        messages: list[dict],
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> AsyncIterator[tuple]:
        """以 plan mode 跑一次对话,只产出 markdown 计划,不调工具。

        复用 self._agent / self.thread_id / checkpointer。事件协议:
            ("text", chunk) / ("done", final) / ("error", msg)
        不会 yield ("tool", ...) / ("confirm_needed", ...)(理论上 plan 模式不调工具)。
        """
        await self._ensure_agent()
        # 规划图不注册工具；即使模型违反提示返回 tool_calls 也没有执行节点。
        # 外部注入的图保留测试/适配接口，执行入口仍受 ContextVar 硬闸约束。
        plan_agent = self._agent
        if self._agent_memory_sig is not None:
            from app.agents.runtime.request_budget import model_budget_middleware
            create = globals().get("create_agent") or __getattr__("create_agent")
            plan_agent = create(
                model=self._model, tools=[], system_prompt=self.assemble_system_prompt(),
                checkpointer=self._checkpointer, middleware=[model_budget_middleware()],
            )

        cancel = cancel_check or self.cancel_check

        # 取历史 + 拼接 plan-mode 提示到 user 消息末尾
        history = self._to_lc_history(messages[:-1] if messages else [])
        last_user = ""
        if messages and messages[-1].get("role") == "user":
            raw = messages[-1]["content"]
            # multimodal（列表）时只往 text 部分追加，别破坏图片
            if isinstance(raw, list):
                new_parts = []
                for p in raw:
                    if isinstance(p, dict) and p.get("type") == "text":
                        new_parts.append({**p, "text": (p.get("text") or "") + self._PLAN_MODE_PROMPT})
                    else:
                        new_parts.append(p)
                last_user = new_parts
            else:
                last_user = (raw or "") + self._PLAN_MODE_PROMPT

        input_payload: dict[str, Any] = {
            "messages": self._checkpoint_input([*history, HumanMessage(content=last_user)])
        }
        config = {
            "configurable": {"thread_id": self.thread_id},
            "metadata": {"plan_mode": "1"},
        }

        # plan 模式简化流程：不跑 checkpoint 救援，只 stream 文本
        visible_text = _VisibleModelText()
        # 台账主键的一部分: **一次模型调用 = 一个 request_index**。
        # 一个回合里模型可能被调用多次 (模型调工具 -> 工具结果 -> 再调模型),
        # 每次都是一次独立的计费请求 —— 按 astream 分配会让后面那次调用
        # 按同一个主键覆盖前面那次, 前几次调用的 token 被静默丢掉。
        # 同一次模型调用里 usage 被 yield 多次时共用同一个 request_index
        # -> 台账按 key 折叠, 不会重复计数。
        usage_calls = _ModelCallUsageTracker()
        try:
            async with aclosing(plan_agent.astream(
                input_payload, config=config, stream_mode="messages",
            )) as stream:
                async for chunk, _meta in stream:
                    if cancel and cancel():
                        yield ("error", "cancelled")
                        return
                    # 抓 LLM API usage 字典 — AIMessageChunk 有 usage_metadata 字段
                    # (LangChain 1.0+), 走 messages 模式时只在最后一个 chunk 带, 直接 yield
                    # meta 事件 (跟 AgentLoop 路径一致, chat_window._on_meta 接收累加)
                    if isinstance(chunk, (AIMessageChunk, AIMessage)):
                        if _meta.get("langgraph_node", "model") != "model":
                            continue
                        usage_meta = getattr(chunk, "usage_metadata", None)
                        if usage_meta:
                            log.debug(
                                "langchain agent.run: chunk type=%s, usage_meta=%r",
                                type(chunk).__name__, usage_meta)
                            try:
                                # 归一化 —— LangChain 的 usage_metadata 里缓存信息
                                # 在 input_token_details (cache_read / cache_creation),
                                # 跟 OpenAI 原始字段名不一样, 必须走同一个 normaliser。
                                usage = normalize_usage(usage_meta)
                                record_usage(usage, backend="standard",
                                             model=getattr(self.llm_cfg, "model", ""),
                                             session_id=getattr(self, "_session_id", "") or "",
                                             request_index=usage_calls.request_index(_meta))
                                yield build_usage_event(usage)
                            except Exception:
                                pass
                        text = visible_text.feed(chunk, _meta)
                        if text:
                            emitted = True
                            yield ("text", text)
                    elif isinstance(chunk, ToolMessage):
                        emitted = True
                        tail = visible_text.end_call()
                        if tail:
                            yield ("text", tail)
                        # plan 模式理论上不该走到这里——万一模型还是调了工具，忽略
                        log.warning(
                            "plan_mode: 模型在 plan 阶段调了工具 %r —— 忽略(plan 模式不允许)",
                            chunk.name,
                        )
            yield ("done", visible_text.final(), {"emotion": visible_text.emotion})
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            log.exception("plan_mode 失败")
            yield ("error", str(e))

    async def _astream_with_retry(self, input_payload, config, cancel,
                                    recovered_after_retry: bool = False):
        """单次 astream 跑,失败时区分是否 2013。

        抛出事件:
          - ("text", ...) / ("tool", ...) / ("done", ...) —— 正常输出
          - ("error", ...)                       —— 终止
          - ("_recovered_retry",)                —— 2013 已清 ckpt,让外层再跑一次
        """
        visible_text = _VisibleModelText()
        # 台账主键的一部分: **一次模型调用 = 一个 request_index**。
        # 一个回合里模型可能被调用多次 (模型调工具 -> 工具结果 -> 再调模型),
        # 每次都是一次独立的计费请求 —— 按 astream 分配会让后面那次调用
        # 按同一个主键覆盖前面那次, 前几次调用的 token 被静默丢掉。
        # 同一次模型调用里 usage 被 yield 多次时共用同一个 request_index
        # -> 台账按 key 折叠, 不会重复计数。
        usage_calls = _ModelCallUsageTracker()
        tool_args: dict[str, dict] = {}
        call_chunks: dict[str, AIMessageChunk] = {}
        grounded_texts: list[str] = []
        missing_editor = False
        desktop_input_attempted = False
        checked_input = False
        holding_tag = False
        pending_replan = ""
        desktop_hint = False
        receipts = set()
        completed_tools = set()
        desktop_fallback = ""
        emitted = False
        try:
            async with aclosing(self._agent.astream(
                input_payload, config=config, stream_mode="messages",
            )) as stream:
                async for chunk, _meta in stream:
                    if cancel and cancel():
                        yield ("error", "cancelled")
                        return
                    if isinstance(chunk, (AIMessageChunk, AIMessage)):
                        if _meta.get("langgraph_node", "model") != "model":
                            continue
                        if isinstance(chunk, AIMessageChunk) and chunk.tool_call_chunks:
                            message_key = str(chunk.id or _meta.get("langgraph_step", "current"))
                            previous = call_chunks.get(message_key)
                            merged = previous + chunk if previous is not None else chunk
                            call_chunks[message_key] = merged
                            for call in merged.tool_calls:
                                if call.get("id"):
                                    tool_args[call["id"]] = call.get("args") or {}
                        else:
                            for call in chunk.tool_calls:
                                if call.get("id"):
                                    tool_args[call["id"]] = call.get("args") or {}
                        # 抓 LLM API usage — AIMessageChunk 末尾带 usage_metadata 字段
                        # (LangChain 1.0+ 在 stream_usage=True 时返)。chat_window._on_meta
                        # 累加到 self._accum_tokens, 状态栏精确显示。
                        usage_meta = getattr(chunk, "usage_metadata", None)
                        if usage_meta:
                            # 归一化 + 落台账; 事件形状跟轻量后端完全一致
                            # (多了 cache_hit / cache_miss / cache_write 三个桶)。
                            usage = normalize_usage(usage_meta)
                            record_usage(usage, backend="standard",
                                         model=getattr(self.llm_cfg, "model", ""),
                                         session_id=getattr(self, "_session_id", "") or "",
                                         request_index=usage_calls.request_index(_meta))
                            yield build_usage_event(usage)
                        text = visible_text.feed(chunk, _meta)
                        if checked_input and (holding_tag or "[" in text):
                            # 写入回执中的标签可能跨块，等核对后再交给气泡及朗读。
                            text = "" if holding_tag else text.partition("[")[0]
                            holding_tag = True
                        if text and not (missing_editor or pending_replan or desktop_hint or receipts):
                            emitted = True
                            yield ("text", text)
                    elif isinstance(chunk, ToolMessage):
                        emitted = True
                        tail = visible_text.end_call()
                        if tail and not (missing_editor or pending_replan or desktop_hint or holding_tag or receipts):
                            yield ("text", tail)
                        name = chunk.name or ""
                        import json as _json
                        args_text = _json.dumps(tool_args.get(chunk.tool_call_id, {}), ensure_ascii=False)
                        result = chunk.content if isinstance(chunk.content, str) else str(chunk.content)
                        missing_editor = False
                        checked_input = holding_tag = False
                        desktop_fallback = ""
                        parsed = None
                        # 确认前被拦截的工具没有执行信封。保留真实原因，避免界面将空回复当成成功。
                        try:
                            parsed = _json.loads(result)
                            sentinel = not isinstance(getattr(chunk, "artifact", None), dict) and isinstance(parsed, dict)
                            if sentinel and name in ("desktop_control", "recycle_file") and parsed.get("tool") == name and parsed.get("status") in (
                                    "error", "blocked", "rejected", "cancelled", "unknown"):
                                # 预检发生在确认前。只显示本地生成的原因，不回显未经批准的窗口名或正文。
                                reason = parsed.get("message") or "桌面操作已停止。"
                                status = parsed["status"]
                                yield ("tool", name, "{}", reason, status, {
                                    "tool_call_id": chunk.tool_call_id,
                                    "error_code": "desktop_preflight" if status == "error" else "desktop_" + status})
                                yield ("done", reason, {})
                                return
                            if sentinel and parsed.get("status") in (
                                "awaiting_confirmation", "rejected", "blocked", "cancelled", "unknown",
                            ):
                                tc_id = getattr(chunk, "tool_call_id", "") or ""
                                args_view = parsed.get("args") or {}
                                yield ("tool", name, _json.dumps(args_view, ensure_ascii=False),
                                       result, parsed["status"], {"tool_call_id": tc_id})
                                return
                        except (ValueError, TypeError):
                            pass  # 普通工具结果,走默认路径
                        # LangChain 自己判失败（参数 schema 校验不过等）→ 内容是
                        # "Error: ..."，界面按前缀判不出失败 → 会显示 ✓。
                        # 补上「失败：」前缀（同一套前缀契约，同 ensure_failure_prefix）。
                        if str(getattr(chunk, "status", "") or "") == "error":
                            result = ensure_failure_prefix(result)
                        artifact = getattr(chunk, "artifact", None)
                        if isinstance(artifact, dict):
                            status = artifact.get("status", "unknown")
                            if artifact.get("error_code") == "user_cancelled":
                                status = "cancelled"
                        elif str(getattr(chunk, "status", "")) == "error":
                            status = "error"
                        else:
                            status, _ = classify_tool_result(name, result)
                        if status == "ok":
                            grounded_texts.append(result)
                            completed_tools.add(name)
                            if name in ("open_website", "send_email"):
                                receipts.add(name)
                        recovery = {}
                        if name == "desktop_control" and isinstance(artifact, dict):
                            plan = tool_args.get(chunk.tool_call_id) or {}
                            if isinstance(plan, dict) and isinstance(plan.get("steps"), list):
                                desktop_input_attempted |= any(isinstance(s, dict) and s.get("action") == "input"
                                                               for s in plan["steps"])
                            if status == "ok" and isinstance(parsed, dict):
                                from app.agents.prompting.intent import current_user_text
                                from app.agents.prompting.reply_guard import desktop_write_requested
                                steps = parsed.get("步骤结果")
                                if isinstance(steps, list) and "已核对输入内容" in steps:
                                    desktop_input_attempted = True
                                    checked_input = True
                                    desktop_fallback = "已填写并核对输入内容。"
                                if isinstance(steps, list) and steps and isinstance(steps[-1], dict):
                                    desktop_fallback = "已识别窗口，尚未核实后续操作。"
                                    # 仅在本轮明确要求写入却只读到文字时暂缓朗读，防止先播出错误结论。
                                    missing_editor = (steps[-1].get("输入框候选数") == 0
                                                      and not desktop_input_attempted
                                                      and desktop_write_requested(current_user_text.get()))
                            code = artifact.get("error_code")
                            if code == "desktop_replan":
                                pending_replan = chunk.tool_call_id
                            elif code == "desktop_hint":
                                desktop_hint = True
                            elif pending_replan and status == "ok" and code == "desktop_recovered":
                                recovery = {"recovers_call_id": pending_replan}
                                pending_replan = ""
                        yield ("tool", name, args_text, result, status,
                               {"tool_call_id": chunk.tool_call_id,
                                **recovery,
                                **({"error_code": artifact["error_code"]}
                                   if isinstance(artifact, dict) and artifact.get("error_code") else {})})
                        if name == "recycle_file" and isinstance(artifact, dict):
                            yield ("done", result.removeprefix("失败："), {})
                            return
                        if name == "desktop_control" and isinstance(artifact, dict):
                            if code in {"desktop_copied", "desktop_sent", "desktop_unknown", "desktop_stopped",
                                        "desktop_music", "desktop_music_partial", "timeout"}:
                                if code == "desktop_copied" and any(
                                        s.get("send") for s in plan.get("steps", []) if isinstance(s, dict)):
                                    yield ("meta", {"event": "desktop_not_sent"})
                                yield ("done", result.removeprefix("失败："), {})
                                return
            final = visible_text.final(grounded_texts)
            if pending_replan:
                final = "未找到原目标，尚未核实点击结果。请检查目标窗口或指定更准确的名称。"
            elif desktop_hint:
                final = "右上区域出现了目标文字，仍无法核实当前会话身份。没有发送消息。"
                yield ("meta", {"event": "desktop_chat_hint"})
            elif missing_editor:
                from app.agents.prompting.reply_guard import missing_editor_reply
                final = missing_editor_reply(final)
                yield ("meta", {"event": "desktop_input_missing"})
            elif checked_input:
                from app.agents.prompting.reply_guard import checked_input_reply
                final = checked_input_reply(final, current_user_text.get())
            if receipts:
                from app.agents.prompting.reply_guard import receipt_reply
                from app.agents.prompting.intent import current_user_text
                only_receipts = completed_tools <= {"open_website", "lookup_email", "search_mail", "send_email"}
                final = receipt_reply("" if only_receipts else final, receipts)
                if "open_website" in receipts and "搜" in current_user_text.get() and only_receipts:
                    yield ("meta", {"event": "website_unverified"})
            yield ("done", final or desktop_fallback, {"emotion": visible_text.emotion if not missing_editor else ""})
            return
        except Exception as e:
            msg = str(e)
            if not emitted and "2013" in msg and "tool call result does not follow tool call" in msg:
                if recovered_after_retry:
                    # 已经重试过一次还 2013 → 不再救
                    log.warning("LangChainAgent: 2013 重试后仍失败")
                    yield ("error", msg)
                    return
                # 清 ckpt;成功后告诉外层再跑一次
                if self._clear_thread_checkpoint():
                    log.warning(
                        "LangChainAgent: 检测到 2013,清掉 thread=%s 的 checkpoint,准备重试",
                        self.thread_id,
                    )
                    yield ("_recovered_retry",)
                    return
                # 没接 checkpointer 之类,清不掉 → 当 error
                yield ("error", "checkpoint 2013 且无法清理")
                return
            raise  # 非 2013 → 让外层 try 接住

    def _clear_thread_checkpoint(self) -> bool:
        """清掉 self.thread_id 在 checkpoint DB 里的所有记录。

        当报 2013 (tool call result does not follow tool call) 时清掉再试。
        """
        try:
            if not self.cfg.enable_checkpointer or not self.cfg.checkpoint_db:
                return False
            from pathlib import Path
            import sqlite3
            db_path = Path(self.cfg.checkpoint_db)
            if not db_path.is_file():
                return False
            conn = sqlite3.connect(str(db_path))
            try:
                cur = conn.execute(
                    "DELETE FROM checkpoints WHERE thread_id = ?",
                    (self.thread_id,),
                )
                ckpt_n = cur.rowcount
                cur = conn.execute(
                    "DELETE FROM writes WHERE thread_id = ?",
                    (self.thread_id,),
                )
                write_n = cur.rowcount
                conn.commit()
                log.info(
                    "LangChainAgent: 清掉 thread=%s 的 checkpoint(ckpt=%d, write=%d)",
                    self.thread_id, ckpt_n, write_n,
                )
                return ckpt_n + write_n > 0
            finally:
                conn.close()
        except Exception as e:  # noqa: BLE001
            log.warning("清 checkpoint 失败:%s", e)
            return False

    def plan_sync(self, messages: list[dict],
                  cancel_check: Optional[Callable[[], bool]] = None,
                  timeout: float = 300.0) -> list[tuple]:
        """同步版 plan():给 _PlanWorker (QThread) 调用 —— 在持久 loop 里跑 async plan(),
        返回所有 (text|done|error, ...) 事件。返回 list 而非 generator,
        跟 run_sync 保持一致,worker 直接 for 迭代即可。
        """
        async def collect() -> list[tuple]:
            out: list[tuple] = []
            async with aclosing(self.plan(messages, cancel_check=cancel_check)) as stream:
                async for ev in stream:
                    out.append(ev)
            return out
        return LangChainAgent._get_loop().run_coro(collect(), timeout=timeout,
                                                 cancel_check=cancel_check or self.cancel_check)

    def run_sync_streaming(self, messages: list[dict], *, context=None,
                          cancel_check=None, timeout: float | None = None,
                          on_event=None, plan=False) -> None:
        """唯一同步执行桥；每个图事件立即规范化并投递，完成只发送一次。"""
        from dataclasses import asdict
        import json
        import uuid
        from app.agents.runtime.events import AgentEvent, RunContext, current_run_context, current_event_sink
        from app.agents.runtime.request_budget import RequestBudget, current_request_budget
        from app.agents.runtime.outcomes import reduce_run_outcome
        timeout = self.cfg.request_timeout_seconds if timeout is None else timeout
        rid = uuid.uuid4().hex
        context = context or current_run_context.get() or RunContext(
            rid, rid, self.thread_id, RequestBudget.from_config(self.cfg, timeout=timeout),
            origin="background" if plan else "user", snapshot=getattr(self, "_companion_state", None))

        context.budget.apply_policy(context.snapshot, self.cfg)
        if context.snapshot is not None:
            self.set_companion_state(context.snapshot)

        completed = threading.Event()
        async def drive():
            ctx_token = current_run_context.set(context)
            budget_token = current_request_budget.set(context.budget)
            seen = []
            final = ""
            emotion = ""
            def emit(kind, payload):
                forward(AgentEvent(kind, context.run_id, payload))
            def forward(event):
                from dataclasses import replace
                event = replace(event, payload={**event.payload, "root_run_id": context.root_run_id,
                                                "parent_run_id": event.payload.get("parent_run_id", context.parent_run_id)})
                seen.append(event)
                if on_event:
                    on_event(event)
            sink_token = current_event_sink.set(forward)
            try:
                iterator = self.plan(messages, cancel_check=cancel_check) if plan else self.run(messages, cancel_check=cancel_check)
                async with aclosing(iterator) as stream:
                    async for ev in stream:
                        kind, *parts = ev
                        if kind == "text":
                            emit("text", {"text": parts[0]})
                        elif kind == "done":
                            final = str(parts[0] or "")
                            emotion = parts[1].get("emotion", "") if len(parts) > 1 else ""
                        elif kind == "tool":
                            name, args, content = parts[:3]
                            status = parts[3] if len(parts) > 3 else "unknown"
                            details = parts[4] if len(parts) > 4 else {}
                            emit("tool", {**details, "tool_name": name, "args": args,
                                 "content": content, "status": status,
                                 "run_id": context.run_id,
                                 "args_digest": hashlib.sha256(json.dumps(
                                     json.loads(args) if isinstance(args, str) else args,
                                     sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()})
                        elif kind == "confirm_needed":
                            emit("confirmation", {"tool_call_id": parts[0],
                                 "tool_name": parts[1], "args": parts[2],
                                 "status": "awaiting_confirmation"})
                        elif kind == "budget_exhausted":
                            emit("error", {"status": "blocked", "message": str(parts[0])})
                            if not final:
                                final = str(parts[0]) + "\n本轮任务尚未全部完成，已执行操作和文件均保留。"
                        elif kind == "error":
                            message = str(parts[0])
                            emit("error", {"message": message,
                                 "status": "cancelled" if message == "cancelled" or (cancel_check and cancel_check()) else "provider_error"})
                        elif kind == "_recovered_retry":
                            emit("meta", {"event": "checkpoint_repaired"})
                        else:
                            emit("reasoning" if kind in ("reasoning", "plan", "reflection") else "meta",
                                 parts[0] if parts and isinstance(parts[0], dict) else {"text": str(parts[0]) if parts else ""})
            except asyncio.CancelledError:
                emit("error", {"status": "cancelled", "message": "已停止本轮请求"})
            except Exception as exc:
                emit("error", {"status": "provider_error", "message": str(exc)})
            finally:
                if cancel_check and cancel_check():
                    seen.append(AgentEvent("completed", context.run_id, {"status": "cancelled"}))
                if final:
                    seen.append(AgentEvent("meta", context.run_id, {"final_text": final}))
                outcome = reduce_run_outcome(context, seen)
                if not final:
                    final = "".join(e.payload.get("text", "") for e in seen if e.kind == "text")
                emit("completed", {"text": final, "status": outcome.status,
                                   "emotion": emotion,
                                   "outcome": asdict(outcome)})
                completed.set()
                current_request_budget.reset(budget_token)
                current_run_context.reset(ctx_token)
                current_event_sink.reset(sink_token)
        import concurrent.futures
        try:
            self._get_loop().run_coro(drive(), timeout=timeout,
                                      cancel_check=cancel_check or self.cancel_check)
        except concurrent.futures.CancelledError:
            # 同步等待层可能先观察到取消；协程 finally 已发完成事件时，
            # 不再把同一次正常取消作为第二个异常交给界面。
            if not completed.is_set():
                raise

    def run_sync(self, messages: list[dict],
                 cancel_check: Optional[Callable[[], bool]] = None,
                 timeout: float = 300.0) -> list[tuple]:
        """评测收集同一事件流，保留命令行测量使用的 tuple 视图。"""
        out = []
        def collect(event):
            p = event.payload
            if event.kind == "completed":
                out.append(("done", p.get("text", "")))
            elif event.kind == "text":
                out.append(("text", p.get("text", "")))
            elif event.kind == "tool":
                out.append(("tool", p.get("tool_name", ""), p.get("args", ""),
                            p.get("content", ""), p.get("status", "unknown"), p))
            elif event.kind == "error":
                out.append(("error", p.get("message", "")))
            else:
                out.append(("meta", p))
        self.run_sync_streaming(messages, cancel_check=cancel_check, timeout=timeout, on_event=collect)
        return out


__all__ = ["LangChainAgent", "LangChainAgentConfig", "convert_tools"]
