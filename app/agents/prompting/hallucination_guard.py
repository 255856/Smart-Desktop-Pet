"""统一权限、状态策略与可信界面确认的 LangChain 中间件。"""
from __future__ import annotations

import json
import logging
from typing import Any

from langchain_core.messages import ToolMessage

from app.agents.tools._risk import (
    TOOL_RISK_LEVEL as _RISK_TABLE,
    is_risky as _is_risky,
)

log = logging.getLogger(__name__)


# 高风险工具：执行前必须由用户在场确认
# _RISKY_TOOLS 从 _risk.TOOL_RISK_LEVEL 派生（≥ LOW），新增/调等级自动同步
_RISKY_TOOLS = frozenset(name for name in _RISK_TABLE if _is_risky(name))

# 防幻觉基线 + confirm 协议 + 高风险工具清单的**唯一出处**
# 搬到共享层（app/agents/prompting/prompt_layer.py）—— 最终 system 字符串由共享层拼装，
# 所有生成入口使用同一份稳定规则。
# 这里保留同名常量，老调用方（tests）不用改。
from app.agents.prompting.prompt_layer import (  # noqa: E402
    anti_hallucination_suffix as _anti_hallucination_suffix,
    risky_prompt_fragment as _risky_prompt_fragment,
)

_RISKY_PROMPT_FRAGMENT = _risky_prompt_fragment()

# 不可信的模型参数必须剥除，授权只来自绑定调用和参数的界面回执。
_CONFIRM_KEY = "__confirmed"


_ANTI_HALLUCINATION_SUFFIX = _anti_hallucination_suffix()

def build_state_strategy(state) -> str:
    """说明与执行中间件读取同一快照，不根据自然语言猜测权限。"""
    if state is None:
        return ""
    try:
        q = state.quantize()
        from app.agents.prompting.companion_policy import build_budget_policy
        from app.agents.runtime.request_budget import RequestBudget
        policy = build_budget_policy(state, RequestBudget())
        parts = [f"桌宠状态策略（版本 {getattr(state, 'version', 0)}）：" ,
                 f"心情 {q['mood']}，饱食 {q['satiety']}，好感 {q['favor']}，等级 {q['level']}。",
                 "普通请求照常回答，SAFE/LOW 工具遵守基础权限。高风险操作始终由界面明确确认。",
                 "心情和饱食均 LOW 时暂停中风险操作；其他中风险在心情、饱食或好感 LOW 时需要确认。",
                 f"执行预算系数 {policy.factor:g}（{policy.reason}），不能扩大用户原有上限。"]
        if q["mood"] == "LOW" or q["satiety"] == "LOW":
            parts.append("优先完成核心任务，避免额外长链路；不拒绝普通聊天。")
        return "\n".join(parts)
    except (AttributeError, TypeError, ValueError):
        return ""


def build_state_strategy_for_thread(thread_id: str) -> str:
    """一行拿到「本轮状态策略文本」= resolve_state + build_state_strategy。

    提示词层与执行闸共用同一个快照
    拿到的文本塞进**每轮动态上下文（user 消息）**，不要进 system prompt。
    """
    from app.agents.memory._companion_registry import get_state_for_thread
    return build_state_strategy(get_state_for_thread(thread_id))


def grounding_dynamic_prompt(request) -> str:
    """参考项目 graphs.py 的 dynamic_prompt_func：拼 system_prompt。

    在原 persona 后面拼**防幻觉基线 + 高风险工具 confirm 协议**（都是稳定内容）。

    这里**不能**拼每轮会变的东西 —— system message 落在 MiniMax 的
    前缀缓存**最长公共前缀**的起点，里面每轮变一次（时间戳！状态策略！）后面全部不再匹配
    （实测缓存命中率 98.9% → 1.5%）：
      - 当前时间 → app.agents.prompting.prompt_layer.build_dynamic_context → user 消息；
      - 桌宠状态策略 → build_state_strategy() → 同一块动态上下文
        （共享层负责注入，所有生成入口使用同一条通道）。

    所以这里的输出只依赖 request.system_prompt —— 跟桌宠状态**无关**，
    逐字节稳定。

    ⚠️ 防幻觉基线 + confirm 协议改由**共享层**
    （app/agents/prompting/prompt_layer.py）拼进最终 system 字符串 —— 这里再拼一次就是
    **重复注入**（模型看到两遍同一段铁律）。
    所以这里改成**幂等透传**：共享层已经拼过就原样返回；
    只有「还没拼过」（老调用方直接调本函数）时才兜底补上。
    """
    base = getattr(request, "system_prompt", None) or ""
    if not base:
        base = "你是一个有用的桌面助手。"
    if _ANTI_HALLUCINATION_SUFFIX in base:
        return base          # 共享层已经拼过 → 透传，不重复注入
    return base + _ANTI_HALLUCINATION_SUFFIX


def _log_risky_tool_call(tool_name: str, args: Any) -> None:
    """高风险工具执行前打醒（日志侧防御层）。"""
    from app.agents.runtime.events import args_digest
    log.info("工具申请：%s 参数摘要=%s", tool_name, args_digest(args))


def _prune_orphan_tool_messages(messages):
    """清掉孤立的 ToolMessage（其 tool_call_id 在前面的 AIMessage.tool_calls 里找不到）。

    checkpointer 持久化的 ToolMessage 可能在新 session 找不到对应 AIMessage
    （LangChain schema 变化、模型切换、或 astream 中途被打断），会导致
    MiniMax API 报 error 2013。每次请求前清洗一遍，丢孤立的 ToolMessage。

    Returns:
        过滤后的 messages（原 list 不变）。
    """
    kept = []
    # 累计到目前为止所有「合法的 tool_call_id」
    valid_ids: set[str] = set()
    for m in messages:
        # 收集 AIMessage 提供的 tool_call_id
        if hasattr(m, "tool_calls"):
            for tc in (m.tool_calls or []):
                tc_id = (tc.get("id") if isinstance(tc, dict) else None) or getattr(tc, "id", None)
                if tc_id:
                    valid_ids.add(tc_id)
        # 过滤 ToolMessage
        if type(m).__name__ == "ToolMessage":
            tcid = getattr(m, "tool_call_id", None)
            if tcid and tcid in valid_ids:
                kept.append(m)
            else:
                log.warning(
                    "HallucinationGuard: 丢弃孤立 ToolMessage tool_call_id=%s "
                    "(前面没有匹配的 AIMessage.tool_call,推测 checkpoint 残留)",
                    tcid,
                )
            continue
        kept.append(m)
    return kept


def build_hallucination_middlewares():
    """构造标准三件 middleware + 新建一个 RiskyToolConfirm 控制器。

    Returns:
        (middlewares_list, confirm_controller):
          - middlewares_list: 3 个标准中间件
              (orphan_tool_pruner / grounding_dynamic_prompt / risky_tool_logger)
            不含 confirm 中间件 —— confirm 中间件必须由调用方用 confirm_controller
            自己 .as_middleware() 生成,以保证 confirm 状态挂在同一个 agent 上。
          - confirm_controller: 新建的 RiskyToolConfirm 实例
    """
    from langchain.agents.middleware import dynamic_prompt, wrap_tool_call, wrap_model_call

    confirm_ctrl = RiskyToolConfirm()

    # wrap_model_call 防御：清掉孤立 ToolMessage（防 MiniMax 'tool call result does not follow tool call' 2013）
    @wrap_model_call
    async def orphan_tool_pruner(request, handler):
        try:
            msgs = getattr(request, "messages", None) or []
            if msgs:
                pruned = _prune_orphan_tool_messages(msgs)
                if len(pruned) != len(msgs):
                    log.info(
                        "HallucinationGuard: 清洗 %d → %d messages (丢弃 %d 个孤立 ToolMessage)",
                        len(msgs), len(pruned), len(msgs) - len(pruned),
                    )
                    request = request.override(messages=pruned)
        except Exception as e:  # noqa: BLE001
            log.exception("OrphanToolPruner: %s", e)
        return await handler(request)

    # dynamic_prompt: 每次调用都重新生成 system_prompt,加上防幻觉基线
    #    + 高风险工具 confirm 协议（都是稳定内容）
    #    （当前时间 / 桌宠状态策略都不在这里 —— 每轮变的东西进 system prompt
    #      会作废 MiniMax 的前缀缓存块, 走动态上下文）
    grounding = dynamic_prompt(grounding_dynamic_prompt)

    # wrap_tool_call：高风险工具执行前打 WARNING 日志（纯日志，不再做拦截）
    @wrap_tool_call
    async def risky_tool_logger(request, handler):
        tc = getattr(request, "tool_call", None) or {}
        tool_name = tc.get("name") if isinstance(tc, dict) else None
        args = tc.get("args") if isinstance(tc, dict) else None
        if tool_name in _RISKY_TOOLS:
            _log_risky_tool_call(tool_name, args)
        return await handler(request)

    return [orphan_tool_pruner, grounding, risky_tool_logger], confirm_ctrl


class RiskyToolConfirm:
    """可信界面确认；待确认记录绑定根请求、调用 ID、工具和参数摘要。"""

    def __init__(self):
        import threading
        self._lock = threading.RLock()
        self._pending = {}
        self._resolved = {}
        self._executing = set()
        self._on_blocked = []
        self.tool_filter = None
        self.tool_denial = None
        self.confirm_always = frozenset()
        self._companion_state = None

    def on_blocked(self, callback):
        self._on_blocked.append(callback)

    def set_companion_state(self, state):
        self._companion_state = state

    def _get_companion_decision(self, name):
        from app.agents.prompting.companion_policy import evaluate_tool
        return evaluate_tool(self._companion_state, name).decision

    def confirm(self, call_id):
        with self._lock:
            if call_id in self._pending:
                self._pending[call_id]["approved"] = True

    def reject(self, call_id):
        with self._lock:
            if call_id in self._pending:
                self._pending[call_id]["approved"] = False

    def is_confirmed(self, call_id):
        with self._lock:
            return self._pending.get(call_id, {}).get("approved") is True

    def is_rejected(self, call_id):
        with self._lock:
            return self._pending.get(call_id, {}).get("approved") is False

    def as_middleware(self):
        import asyncio
        import copy
        import uuid
        from langchain.agents.middleware import wrap_tool_call
        from app.agents.runtime.events import (AgentEvent, current_run_context,
            current_event_sink, current_tool_grant, current_script, current_recycle_target, args_digest)
        from app.core.execution_context import current_request_cancel
        from app.agents.prompting.companion_policy import evaluate_tool, Decision

        outer = self

        @wrap_tool_call
        async def gate(request, handler):
            tc = getattr(request, "tool_call", None) or {}
            ctx = current_run_context.get()
            if tc.get("name") not in ("desktop_control", "recycle_file") or not ctx:
                return await checked_call(request, handler)
            # 模型可能并行查询多个窗口。序列化整个操作，避免争用确认框和执行器。
            # 并发提交的写操作不能依赖尚未返回的观察结果，也不能在失败后继续排队执行。
            busy = ctx.desktop_lock.locked()
            async with ctx.desktop_lock:
                return await checked_call(request, handler, queued=busy)

        async def checked_call(request, handler, *, queued=False):
            tc = getattr(request, "tool_call", None) or {}
            name, call_id = tc.get("name", ""), tc.get("id", "")
            args = copy.deepcopy(tc.get("args") or {})
            if isinstance(args, dict):
                args.pop(_CONFIRM_KEY, None)  # 任意模型标记都不构成授权。
            ctx = current_run_context.get()
            root = ctx.root_run_id if ctx else "isolated"
            binding = (root, call_id, name, args_digest(args))
            key = (root, call_id)
            def stopped(status, message):
                return ToolMessage(content=json.dumps({"status": status, "tool": name,
                    "message": message}, ensure_ascii=False), tool_call_id=call_id, name=name)
            if outer.tool_filter and not outer.tool_filter(name, args):
                if outer.tool_denial:
                    return stopped("blocked", outer.tool_denial(name, args) or "当前设备授权已变更，请重新检查。")
                return stopped("blocked", "当前设备未授权此操作或参数超出范围。")
            with outer._lock:
                if key in outer._executing:
                    return stopped("blocked", "此工具调用正在执行，不会重复提交。")
                if key in outer._resolved:
                    old_binding, result = outer._resolved[key]
                    return result if old_binding == binding else stopped("blocked", "工具调用参数已改变，必须重新申请确认。")
            from app.agents.tools._risk import INTERACTIVE_TOOLS
            if name in INTERACTIVE_TOOLS and (not ctx or not ctx.interactive):
                return stopped("blocked", "此工具仅限用户主动聊天时使用。")
            from app.agents.prompting.intent import current_user_text, removal_request, RECYCLE_TOOLS
            from app.agents.tools import _recycle
            removal = removal_request(current_user_text.get())
            if removal and name not in RECYCLE_TOOLS:
                return stopped("blocked", "删除文件仅可使用回收站，请核对单个文件的完整路径。")
            recycle = None
            script = None
            if name == "run_script" and isinstance(args, dict) and "script_path" in args:
                from app.agents.tools._runner import review_script
                script = await asyncio.to_thread(review_script, args.get("script_path"))
                if script is None:
                    return stopped("blocked", "无法读取脚本预览。请核对脚本路径、类型和读取权限，未执行。")
            if name == "recycle_file":
                if (not removal or queued or ctx.recycle_attempts or not isinstance(args, dict)
                        or set(args) != {"path"}):
                    return stopped("blocked", "请单独指定一个要移入回收站的文件。")
                try:
                    recycle = await asyncio.to_thread(_recycle.requested_target, args["path"], current_user_text.get())
                except ValueError as exc:
                    return stopped("blocked", str(exc))
            if name == "send_email" and (not isinstance(args, dict) or not ctx.mail_target(args)):
                return stopped("blocked", "请先在本轮用 lookup_email 核对联系人，或用 search_mail 定位原信并使用返回的地址和回复主题。")
            from app.agents.memory.privacy import sensitive_memory
            base = (Decision.CONFIRM if name == "remember_fact" and sensitive_memory(args)
                    else Decision.ALLOW)
            policy = evaluate_tool(ctx.snapshot if ctx and ctx.snapshot else outer._companion_state, name, base)
            from app.agents.memory._companion_log import trace_decision
            from app.agents.tools._risk import risk_for_tool
            state = ctx.snapshot if ctx and ctx.snapshot else outer._companion_state
            q = state.quantize() if state else {}
            try:
                trace_decision(thread_id=ctx.thread_id if ctx else "isolated", tool=name,
                    risk=risk_for_tool(name), decision=policy.decision,
                    sat=q.get("satiety", "MID"), mood=q.get("mood", "MID"),
                    level=q.get("level", "MID"), favor=q.get("favor", "MID"),
                    run_id=ctx.run_id if ctx else "", root_run_id=root,
                    parent_run_id=ctx.parent_run_id if ctx else None,
                    tool_call_id=call_id, args_digest=binding[-1], state_version=policy.state_version,
                    rule_id=policy.rule_id, reason=policy.reason)
            except Exception:
                log.exception("决策追踪写入失败")
            if policy.decision in (Decision.REFUSE, Decision.REJECT):
                return stopped("blocked", policy.reason)
            cancel = current_request_cancel.get()
            from app.infra.desktop_plan import (DesktopPlan, DesktopTaskChoice, VisionChoice, current_plan,
                                                Stop, PlanError, check_input_targets)
            desktop = None
            if name == "desktop_control":
                from app.infra.windows_desktop import prepare
                try:
                    if cancel and cancel():
                        return stopped("cancelled", "请求已取消。")
                    from app.agents.prompting.intent import matches_search, music_options, linked_desktop_task
                    from app.infra.desktop_plan import MUSIC_ACTIONS, validate, WindowMissing
                    from app.agents.prompting.intent import music_window_action
                    steps = args.get("steps") if isinstance(args, dict) else None
                    validate(steps)
                    if queued and any(s["action"] not in ("observe", "wait") for s in steps):
                        raise PlanError("不并行执行桌面操作，请将有先后顺序的步骤放在同一次调用中。")
                    step = steps[0]
                    text = current_user_text.get()
                    if (step["action"] in MUSIC_ACTIONS or music_window_action(text)) and (
                            step["action"] != music_window_action(text)):
                        raise PlanError("请明确要求暂停网易云音乐或关闭网易云音乐主窗口。")
                    music = music_options(text)
                    if step["action"] == "search":
                        if not matches_search(step, text):
                            raise PlanError("请明确指定搜索应用和原文搜索词。只要求填写时不会提交。")
                        if ctx.desktop_searches:
                            raise Stop("本轮已发起搜索，未重复提交。")
                    elif music and linked_desktop_task(text):
                        raise PlanError("请直接使用网易云音乐的单步搜索，播放由本轮原话和确认决定。")
                    else:
                        music = None
                    try:
                        scope = await asyncio.to_thread(prepare, steps)
                    except WindowMissing:
                        if not (music and music.launch):
                            raise
                        # 尚无可冻结的窗口。只在确认后启动，并在隔离进程内绑定唯一主窗口。
                        scope = {}
                    if binding[-1] in ctx.desktop_replans:
                        raise PlanError("上次未找到目标，不能原样重复点击，请核对目标。")
                    if ctx.desktop_uncertain and any(s["action"] in ("input", "click", "search", *MUSIC_ACTIONS) or s.get("send")
                                                     for s in args["steps"]):
                        raise PlanError("之前的操作结果不确定，请先人工核对，未继续执行。")
                    check_input_targets(args["steps"], scope, ctx.desktop_no_edits)
                    task_goal = current_user_text.get().strip() or "完成当前桌面操作"
                    task_binding = args_digest({"goal": task_goal})
                    until = ctx.desktop_task_authorization.reserve(root, args["steps"], scope, task_binding)
                    desktop = DesktopPlan(binding, scope, expires=until, task_goal=task_goal, music=music)
                    if step["action"] == "vision":
                        from app.agents.tools._desktop_vision import configured_vision
                        desktop = DesktopPlan(binding, scope, vision=configured_vision())
                    if step["action"] == "draft":
                        from app.infra.desktop_message import prepare_review
                        if ctx.desktop_submitted:
                            return stopped("blocked", "本轮已经处理过发送请求，请核对应用，勿重发。")
                        review, adapter = await asyncio.to_thread(prepare_review, scope[step["window"]], step)
                        desktop = DesktopPlan(binding, scope, review=review, adapter=adapter)
                except PlanError as exc:
                    ctx.desktop_task_authorization.revoke()
                    return stopped("error", str(exc))
                except Stop as exc:
                    ctx.desktop_task_authorization.revoke()
                    return stopped("blocked", str(exc))
            if name in outer.confirm_always or (policy.decision == Decision.CONFIRM and not (desktop and desktop.expires)):
                if not outer._on_blocked:
                    return stopped("blocked", "当前没有可信确认界面，未执行工具。")
                with outer._lock:
                    if call_id in outer._pending:
                        return stopped("blocked", "此工具调用正在等待确认。")
                    pending = {"binding": binding, "approved": None, "nonce": uuid.uuid4().hex}
                    outer._pending[call_id] = pending
                sink = current_event_sink.get()
                if sink and ctx:
                    sink(AgentEvent("confirmation", ctx.run_id, {"root_run_id": root,
                        "tool_call_id": call_id, "tool_name": name, "args_digest": binding[-1],
                        "status": "awaiting_confirmation", "state_version": policy.state_version}))
                try:
                    # 回调只能将显示的原参数交给用户；修改它会使授权失效。
                    shown = copy.deepcopy(args)
                    async def ask():
                        current_script.set(script)
                        current_recycle_target.set(recycle)
                        if desktop:
                            current_plan.set(desktop)
                        for callback in tuple(outer._on_blocked):
                            result = await asyncio.to_thread(callback, call_id, name, shown)
                            if result is not None:
                                return result
                        return pending["approved"]
                    task = asyncio.create_task(ask())
                    deadline = asyncio.get_running_loop().time() + 65
                    try:
                        while not task.done():
                            if cancel and cancel():
                                return stopped("cancelled", "确认等待已取消，未执行工具。")
                            if asyncio.get_running_loop().time() >= deadline:
                                return stopped("blocked", "确认超时，未执行工具。")
                            await asyncio.wait({task}, timeout=.05)
                        approved = task.result()
                    finally:
                        if not task.done():
                            task.cancel()
                    if desktop and desktop.vision:
                        approved = isinstance(approved, VisionChoice) if approved is not None else None
                    if desktop and desktop.review:
                        from app.infra.desktop_message import MessageChoice
                        if isinstance(approved, MessageChoice) and (
                                approved.action == "copy" or (approved.action == "send" and review.can_send)):
                            desktop = DesktopPlan(binding, scope, review=review, adapter=adapter, choice=approved)
                            approved = True
                        elif approved is not False:
                            approved = None
                    if desktop and isinstance(approved, DesktopTaskChoice) and args_digest(shown) == binding[-1]:
                        until = ctx.desktop_task_authorization.authorize(
                            root, args["steps"], scope, task_binding)
                        desktop = DesktopPlan(binding, scope, expires=until, task_goal=task_goal)
                        approved = until is not None
                    if approved is not True or args_digest(shown) != binding[-1]:
                        result = stopped("rejected" if approved is False else "blocked", "未获得本次操作的有效确认。")
                        with outer._lock:
                            outer._resolved[key] = (binding, result)
                        return result
                finally:
                    with outer._lock:
                        outer._pending.pop(call_id, None)
            if cancel and cancel():
                return stopped("cancelled", "请求已取消。")
            if outer.tool_filter and not outer.tool_filter(name, args):
                return stopped("blocked", "设备授权已失效。")
            # 到实际注册表执行时仍校验白名单、等级、参数与预算。
            clean_request = request.override(tool_call={**tc, "args": args})
            with outer._lock:
                outer._executing.add(key)
            plan_token = current_plan.set(desktop)
            recycle_token = current_recycle_target.set(recycle)
            script_token = current_script.set(script)
            grant = current_tool_grant.set(binding)
            from app.core.execution_context import current_browser_dispatch
            loop = asyncio.get_running_loop()
            def dispatch(registry, tool_name, tool_args):
                async def invoke_child():
                    from app.agents.runtime.langchain_agent import _internal_tool_to_langchain
                    from app.agents.tools._core import ToolResult
                    child_tool = _internal_tool_to_langchain(registry._tools[tool_name], registry)
                    child_request = request.override(tool=child_tool, tool_call={
                        "type": "tool_call", "id": call_id + ":browser", "name": tool_name, "args": tool_args})
                    async def execute_child(req):
                        return await child_tool.ainvoke(req.tool_call)
                    reply = await gate.awrap_tool_call(child_request, execute_child)
                    artifact = reply.artifact if isinstance(reply.artifact, dict) else {}
                    if artifact:
                        return ToolResult(artifact.get("status", "unknown"), reply.content,
                                          error_code=artifact.get("error_code", ""))
                    payload = json.loads(reply.content)
                    return ToolResult(payload.get("status", "unknown"), payload.get("message", reply.content))
                return asyncio.run_coroutine_threadsafe(invoke_child(), loop).result()
            dispatch_token = current_browser_dispatch.set(dispatch if name == "browser" else None)
            try:
                result = await handler(clean_request)
                with outer._lock:
                    outer._resolved[key] = (binding, result)
                return result
            except BaseException:
                with outer._lock:
                    outer._resolved[key] = (binding, stopped("unknown", "执行结果未能确认，请勿重放此调用。"))
                raise
            finally:
                current_browser_dispatch.reset(dispatch_token)
                with outer._lock:
                    outer._executing.discard(key)
                current_plan.reset(plan_token)
                current_recycle_target.reset(recycle_token)
                current_script.reset(script_token)
                current_tool_grant.reset(grant)

        return gate


__all__ = ["RiskyToolConfirm", "build_hallucination_middlewares",
           "build_state_strategy", "build_state_strategy_for_thread"]
