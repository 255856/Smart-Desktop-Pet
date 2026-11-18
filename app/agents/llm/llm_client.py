"""大模型客户端（OpenAI 兼容协议，支持流式 + 推理模型 + Ollama + 中文清洗）。"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import AsyncIterator, Callable, Optional
import asyncio

import httpx

from app.core.configuration.config import LLMConfig
from app.core.configuration.api_keys import is_placeholder_key
from app.agents.llm.token_ledger import next_request_index, record_usage
from app.agents.runtime.request_budget import current_request_budget, RequestBudgetExceeded
from app.agents.prompting.prompt_layer import (  # noqa: F401  (兼容导出: CHINESE_SYSTEM_SUFFIX / DYNAMIC_CONTEXT_HEADER)
    CHINESE_SYSTEM_SUFFIX,
    DYNAMIC_CONTEXT_HEADER,
    build_dynamic_block,
    build_system_prompt,
    build_turn_context,
    load_style_guide,
)

from app.agents.llm.response import (
    THINK_TAG_START,
    THINK_TAG_END,
    _ThinkBlockFilter,
    load_output_budget,
    _waste_estimate_tokens,
    sanitize_text,
    is_cot_only_reply,
    ChatMessage,
    _extract_text_chunk,
    _extract_reasoning_chunk,
    _answer_from_reasoning,
    _MAX_REASONING_ANSWER_CHARS,
    normalize_usage,
    build_usage_event,
)
from app.agents.prompting.prompt_layer import (
    _build_full_system_prompt,
)

log = logging.getLogger(__name__)

# 瞬时故障重试：429 限流、5xx 网关/过载、529 集群繁忙
_TRANSIENT_STATUS = (408, 409, 425, 429, 500, 502, 503, 504, 529)
_TRANSIENT_MAX_ATTEMPTS = 3      # 含首次，共最多 3 次
_TRANSIENT_BACKOFF_S = 1.5       # 线性退避：1.5s / 3.0s

# 不发 tool_choice 的模型（实测发出去命中率反而崩掉）
# 出厂预置（小写，比较前先 norm）；运行期学到的条目分开存
_TOOL_CHOICE_SEED: frozenset[str] = frozenset({"minimax-m3"})
_TOOL_CHOICE_IGNORED: set[str] = set(_TOOL_CHOICE_SEED)

# 运行期学到的名单落盘位置（重启后不用再白探测一次）。
_TOOL_CHOICE_CACHE = Path("data/tool_choice_unsupported.json")


def _norm_model(model: str) -> str:
    """模型名归一化（比较前先 norm）。"""
    return (model or "").strip().lower()


def _load_tool_choice_ignored() -> None:
    try:
        if _TOOL_CHOICE_CACHE.is_file():
            for name in json.loads(_TOOL_CHOICE_CACHE.read_text(encoding="utf-8")) or []:
                if isinstance(name, str) and name.strip():
                    _TOOL_CHOICE_IGNORED.add(_norm_model(name))
    except Exception:  # noqa: BLE001
        log.debug("读取 tool_choice 黑名单失败，忽略", exc_info=True)


def _note_tool_choice_ignored(model: str) -> None:
    key = _norm_model(model)
    if not key or key in _TOOL_CHOICE_IGNORED:
        return
    _TOOL_CHOICE_IGNORED.add(key)
    log.info("LLMClient: 记录 %s 会忽略 tool_choice=required，"
             "后续请求直接用 prompt 强制", model)
    try:
        _TOOL_CHOICE_CACHE.parent.mkdir(parents=True, exist_ok=True)
        _TOOL_CHOICE_CACHE.write_text(
            json.dumps(sorted(_TOOL_CHOICE_IGNORED), ensure_ascii=False, indent=1),
            encoding="utf-8")
    except Exception:  # noqa: BLE001
        log.debug("写 tool_choice 黑名单失败，忽略", exc_info=True)


def _tool_choice_is_ignored(model: str) -> bool:
    return _norm_model(model) in _TOOL_CHOICE_IGNORED


_load_tool_choice_ignored()

# 推理模型的 think 标签（DeepSeek-r1 等原生标签格式）




#: 旧名保留（内部用过）—— 两条后端现在都直接用公开名 ThinkBlockFilter


# ---------------------------------------------------------------------------
# 「整轮只有思维链」的重问参数（**两条后端共用**）
# ---------------------------------------------------------------------------
#
# ReAct 后端（app/agents/runtime/agent.py）和 standard 后端（app/agents/runtime/langchain_agent.py）
# 踩的是同一个坑：MiniMax-M3 的思维链计入 max_tokens，CoT 比输出预算还长 →
# 整条回复在 CoT 中间被截断 → 清洗完什么都不剩 → 主人只看到空气泡。
#
# 判据（is_cot_only_reply）、提示语、标记、预算都放在这里 —— **只有一份**。
# 两个后端的重问行为因此完全一致（提示语不一样，模型行为就会分叉）。

#: 重试上限：最多重问一次，绝不连发

#: 重问时给模型的提示：上一条回复只有思维链，主人什么都没看到

#: 重问时在 assistant 位置留的标记。
#: ⚠️ 不把整段思维链回灌给模型：回灌会诱发它继续写思维链，还白烧 prompt token。

#: 重问时给模型的提示：上一条回复被截断，主人只看到半句话

#: 重问时在 assistant 位置留的标记（截断那条）

#: 重问时的输出预算：原预算已经被 CoT 吃光了，重问必须给更多空间，
#: 否则重问还是同样的截断（实测 1024 → 4096 才有意义）。
#: ⚠️ 只作用在**这一次**重问请求上，其它请求的预算不变（成本可控）。


# ---------------------------------------------------------------------------
# 输出侧预算（按场景分级）—— 一句闲聊不该跟一篇长回答用同一个预算
# ---------------------------------------------------------------------------
#
# 背景：config.yaml 的 llm.max_tokens 是**所有请求共用**的天花板，于是一句
# 「几点了」也拿到 4096。max_tokens 是天花板不是预付款（实测 1024 → 用了
# 4281 token，4096 → 用了 3380），所以真正的浪费不是「预算给大了」，而是
# **思维链把预算吃光、正文一个字没出** —— 那时候整条回复被丢掉重问一遍。
#
# 这里做两件事：
# 分档：按场景选一份输出预算（短闲聊用小档，长回答/工具密集用满档）；
# 早期止损：思维链用掉预算的一大半、还没吐出任何可见正文 →
#      **停掉这次请求**（剩下的预算不再烧），交给上层用满档重问一次。
#
# 配置在 app/core/configuration/companion_config.yaml 的 output_budget 段
# （**不读 config.yaml**，那里放 API key）。

#: companion_config.yaml 里输出预算段的键名

#: 场景档位名（短闲聊 / 普通问题 / 长回答或工具密集）


















# 中文约束片段：以对话示例形式给出，强化但避免被模型当成"待输出文本"复述
#
# 常量搬进共享层 app/agents/prompting/prompt_layer.py（两个后端都得有它
# 否则 ReAct 与 standard 发出去的 system prompt 长得不一样）。
# 上面那行 import 保留同名导出，老调用方（tests / scripts）不用改。
# 末尾的硬上限「回复 1~3 句」已删，换成共享层里的【回复长度】策略。


# --------------------------------------------------------------------------
# 改写模型散文的那一族正则已移除（业主裁决）
# --------------------------------------------------------------------------
# 业主原话：「我代码里对模型输出用了很多正则表达式进行限制输出，我觉得没必要硬限制」。
#
# 删掉的是**改写模型散文 / 猜模型意图**的一整族：
#   _META_NARRATION_RE / _LONG_PAREN_RE             括号式自言自语、超长括号
#   _META_TOOL_TALK_RE / _META_SHOULD_USE_TOOL_RE   工具独白、建议句
#   _META_PLAN_NARRATION_RE / _META_USER_REPEAT_RE  规划复述、「用户说…」
#   _META_SELF_PLAN_RE / _META_PROMPT_ECHO_RE       system prompt 复读
#   _META_RULE_KEYWORDS_RE / _META_CHAR_SHEET_RE    规则复读、角色卡罗列
#   _META_USER_REPEAT_SENT_RE / _META_SELF_PLAN_SENT_RE
#   _META_PLAN_CONTEXT_RE / _META_TOOL_SENT_RE
#   _META_PROCESS_CLAUSE_RE / _NUMBERED_RULE_RE
#   _NARRATION_SENT_RE / _INTERNAL_VOCAB_RE / _INTERNAL_CHECKLIST_LINE_RE
#   _ANSWER_ANCHOR_RE / _EMOJI_PATTERN
# 以及只为驱动它们而存在的判别器
#   _TRANSITION_WORDS / _TOOL_CALL_MARKER / _TOOL_CALL_MARKER_RE。
#
# 为什么删：实测它们吃掉的常常是**人话** ——
#   「让我看看。」「主人说今天会下雨，我记着呢。」
#   「不要用那个杯子啦，会烫到主人的。」「（我打算明天早点睡）」
#   「打开 QQ 的方式有很多种呢」……
# 它们真正想解决的问题（模型复述 prompt / 输出工具独白）是 **prompt 问题**，
# 现在由 characters/style-guide.md + 共享 prompt 层（app/agents/prompting/prompt_layer.py）
# 承载，残局由 CoT-only 重试、低中文占比重试与空回复兜底轮换兜住。
#
# 留下的只剩「删模型工件、不碰人话」的一类：<think> 块、情绪标签、
# schema 结果回显行、句末切分，以及英文 CoT 漏进正文的占比判定。


# 情绪标签词（系统铁律：模型不应输出，出现即剥，无论在句尾还是句中）
# 任意位置的完整情绪标签
# 未闭合的情绪标签（流式截断 / 模型漏写右括号）
# 孤立的 think 结束标签（起始标签已在更早 chunk 剥离）

# 句子切分（保留分隔符）






# 行首序号（1. / 1) / 1、/ 第1点）—— schema 回显行判定用
# 「工具名（成功）」「工具名（失败）：…」这种 schema 结果回显


#: 中文占比低于该值 → 判定「这条回复几乎不是中文」（清洗后会被整段丢弃）








#: 判定「原文里出现过思维链标签」用（开标签 / 闭标签都算）














# LLMError 已迁移到 app.core.errors —— 这里 re-export 以保持向后兼容
from app.core.errors import LLMError  # noqa: E402, F401










# 从思考痕迹里捞出来的答案，最长多少字才算「答案」而不是「整段自述」




# --------------------------------------------------------------------------
# 本轮易变上下文（当前时间 / 桌宠实时状态）
# --------------------------------------------------------------------------
# 为什么它不能进 system prompt
# ----------------------
#   MiniMax 的 prompt cache 命中的是**最长公共前缀**，粒度是 128-token 页
#   （实测：命中数恒为 128 的整数倍 —— 7808/7936/8064/8192/8960）。
#   system message 在**最前面**，它里面任何一处每轮变化（时间戳！）都会让
#   **它后面的一切**不再匹配 —— 实测命中率从 98.9% 掉到 1.5%。
#   注意：不是「必须凑满 8192 才命中」；真命中时复用的前缀可以只有 7808 token。
#   所以每轮变的东西一律走 **user 消息**（排在主人这句话前面）。
#
# 为什么用「独立的 user 消息」而不是拼进主人那句话
# --------------------------------------------
#   主人原话保持字节不变：意图判定（detect_action_intent）和动作计数
#   （count_request_actions）读的是最后一条 user 消息的原文，前面拼东西
#   会让这两个判定看到不该看到的内容。

#: 动态上下文消息的标记行（同时用作幂等判断）—— 定义在共享层，这里兼容导出。












# ---------------------------------------------------------------------------
# usage 归一化：各家 provider 的字段名千奇百怪，统一成一份「桶」字典
# ---------------------------------------------------------------------------
#
# 支持的拼写（provider -> 字段名）：
#
#   prompt tokens    prompt_tokens(OpenAI) / input_tokens(Anthropic, LangChain)
#                    / prompt_token_count(Gemini)
#   completion       completion_tokens(OpenAI) / output_tokens(Anthropic, LangChain)
#                    / candidates_token_count(Gemini)
#   total            total_tokens / total_token_count
#   cache hit        prompt_tokens_details.cached_tokens(OpenAI)
#                    prompt_cache_hit_tokens(DeepSeek) / cache_hit_tokens
#                    cache_read_input_tokens(Anthropic) / cache_read_tokens
#                    input_token_details.cache_read(LangChain)
#                    cached_content_token_count(Gemini)
#   cache write      cache_creation_input_tokens(Anthropic) / cache_write_tokens
#                    input_token_details.cache_creation(LangChain)
#   cache miss       prompt_cache_miss_tokens(DeepSeek) / cache_miss_tokens
#
# 语义差别（决定「未命中」怎么算，算错就会得出假的命中率）：
#   subset    命中数是 prompt_tokens 的**子集**（OpenAI / DeepSeek）
#             -> 未命中 = prompt_tokens - 命中数
#   exclusive prompt_tokens **不含**命中数（Anthropic 原始载荷）
#             -> 未命中 = prompt_tokens（写缓存的 token 也要算「没命中」，
#                因为写缓存同样要现算）
#   注: LangChain 的 usage_metadata.input_token_details.cache_read 走 subset ——
#   LangChain 的 input_tokens 就是 OpenAI 的 prompt_tokens（含缓存命中那部分），
#   这样同一次请求走哪条路径算出来的桶都一样。
#
# 认不出来的形状 -> 全 0 + got_real=False（上层回退到字符估算）。












#: 认得出来的 usage 字段（用来判断 provider 到底返没返 usage）








class LLMClient:
    # 「必须调工具」的 prompt 强制已经用了几次（同一轮对话内）。
    # 类属性兜底：测试里常用 LLMClient.__new__(LLMClient) 绕过 __init__。
    _force_attempts = 0

    def __init__(
        self,
        cfg: LLMConfig,
        system_prompt: str,
        request_timeout_s: int | None = None,
        *,
        system_prompt_is_complete: bool = False,
    ):
        self.cfg = cfg
        # 原始人设（+ 上游注入的会话上下文）留一份：
        # ReAct 后端（agent.AgentLoop）起跑前要用它 **加工具手册** 重拼一次
        # —— 工具注册表 / 当前等级只有那边拿得到，两个后端才拼得一模一样。
        self.base_system_prompt = system_prompt or ""
        # 摘要等独立任务已有完整指令，不读取主聊天的身份记忆或角色上下文。
        self.system_prompt = (self.base_system_prompt if system_prompt_is_complete
                              else _build_full_system_prompt(self.base_system_prompt))
        # 单次 chat 超时：调用方显式传(来自 chat.request_timeout_s)优先,否则用 cfg.timeout。
        self._request_timeout_s = (
            cfg.timeout if request_timeout_s is None else int(request_timeout_s)
        )
        # 共享的异步 HTTP 客户端（连接池复用）
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(self._request_timeout_s, connect=10.0),
        )
        # 「必须调工具」的 prompt 强制已经用了几次（同一轮对话内）。
        # 用它让重试的请求**真正不同于上一次**——否则第 2..N 次请求是
        # 字节级相同的重复调用（费钱且慢）。模型真调了工具就清零。
        self._force_attempts = 0

    async def close(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> "LLMClient":
        return self

    async def __aexit__(self, *args) -> None:
        await self.close()

    def _build_payload(self, messages: list[ChatMessage]) -> dict:
        full = [ChatMessage(role="system", content=self.system_prompt).__dict__]
        full.extend({"role": m.role, "content": m.content} for m in messages)
        payload = {
            "model": self.cfg.model,
            "messages": full,
            "temperature": self.cfg.temperature,
            "max_tokens": self.cfg.max_tokens,
            "stream": self.cfg.stream,
        }
        # 推理强度：仅推理模型支持，非空才带
        effort = getattr(self.cfg, "reasoning_effort", None)
        if effort:
            payload["reasoning_effort"] = effort
        # 让 API 在最后 chunk 返回真实 token usage (miniMax 标准协议
        # 支持, OpenAI 兼容). stream=True 时默认不返, 加这个选项 server 才发。
        # 状态栏精确显示 token 数, 不再走 "字符数/4" 粗估。
        payload["stream_options"] = {"include_usage": True}
        return payload

    # -------------------- 视觉输入 --------------------
    @staticmethod
    def build_vision_messages(
        text: str,
        image_data_urls: list[str],
        history: Optional[list[ChatMessage]] = None,
    ) -> list[ChatMessage]:
        """构造 multimodal message list:history + 一条 user (text + images)。

        后端会自动 base64 解码 image_url,不需要再 base64 一次。
        """
        from app.agents.llm.vision import build_multimodal_content
        out: list[ChatMessage] = list(history or [])
        out.append(ChatMessage(
            role="user",
            content=build_multimodal_content(text, image_data_urls),
        ))
        return out

    async def _fetch_non_streaming(self, messages: list[ChatMessage]) -> str:
        """非流式 fallback：拿 Ollama 自动拆分后的 message.content。"""
        payload = self._build_payload(messages)
        return await self._fetch_non_streaming_payload(payload)

    async def _fetch_non_streaming_payload(self, payload: dict) -> str:
        """用现成的 payload 发一次非流式请求。

        payload["messages"] 原样使用（**含 system 消息**，不做 [1:] 切片），
        避免重试时把「人设 / 中文约束 / 工具规则」丢掉。
        复用同一个 self._client，不新建连接。
        """
        budget = current_request_budget.get()
        if budget is not None:
            budget.claim("non_streaming_fallback")
        url = self.cfg.base_url.rstrip("/") + "/chat/completions"
        payload = {**payload, "stream": False}
        headers = {
            "Authorization": f"Bearer {self.cfg.api_key}",
            "Content-Type": "application/json",
        }
        try:
            request = self._client.post(url, json=payload, headers=headers)
            resp = (await asyncio.wait_for(request, budget.remaining)
                    if budget is not None else await request)
        except asyncio.TimeoutError as exc:
            if budget is not None:
                raise RequestBudgetExceeded("本轮模型请求已超时，请稍后重试。") from exc
            return ""
        except Exception as e:  # noqa: BLE001
            log.warning("非流式 fallback 请求失败: %s", e)
            return ""
        if resp.status_code != 200:
            log.warning("非流式 fallback HTTP %d: %s", resp.status_code,
                        resp.text[:200])
            return ""
        obj = resp.json()
        choices = obj.get("choices") or []
        if not choices:
            return ""
        msg = choices[0].get("message") or {}
        content = msg.get("content") or ""
        if content:
            return sanitize_text(content)
        # 退化：从 reasoning 末尾找 answer
        reasoning = msg.get("reasoning") or msg.get("reasoning_content") or ""
        return _answer_from_reasoning(reasoning)

    async def chat_stream(
        self,
        messages: list[ChatMessage],
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> AsyncIterator[str]:
        """异步流式调用，逐 token 产出 content（自动清洗 emoji）。

        关键：区分「思考内容」和「最终回复」——
        - delta.content → 最终回复（yield 给 UI 显示）
        - delta.reasoning_content / delta.reasoning → 推理模型的思考痕迹
          （直接丢弃，绝不 yield 给 UI）

        还会处理 `` / `` 这种内嵌标签（DeepSeek-r1 早期格式）——
        如果 content 字段里塞了 `` 标签，剥掉标签内的内容，只 yield 正文。
        """
        if is_placeholder_key(self.cfg.api_key):
            raise LLMError("未配置 API Key，请先在 config.yaml 填好 llm.api_key（当前是占位符）")

        # 关了流式就别再发 SSE —— 之前照发流式、等收不到 content 再 fallback
        # 重发一次非流式，等于同一个请求发两遍（费钱且慢）。
        if not getattr(self.cfg, "stream", True):
            full = await self._fetch_non_streaming(messages)
            if full:
                yield full
            return

        url = self.cfg.base_url.rstrip("/") + "/chat/completions"
        payload = self._build_payload(messages)
        headers = {
            "Authorization": f"Bearer {self.cfg.api_key}",
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
        }

        saw_content = False
        reasoning_parts: list[str] = []   # 推理模型的思考痕迹（不 yield 给 UI）
        # 攒 LLM API 返回的 usage 字段 (prompt/completion/total + 缓存三桶)。
        # 多个 chunk 里同一字段会重复, 后到的覆盖先到的 (流式协议最后一条 SSE
        # 通常带累计总量, 前面的可能只有部分增量)。
        # 这里存**原始载荷**, 收完统一交给 normalize_usage() 归一化 ——
        # 各家 provider 的字段名不一样 (cached_tokens / prompt_cache_hit_tokens /
        # cache_read_input_tokens ...), 现场按名字读字段必然漏掉缓存桶。
        usage_acc: dict = {}
        # 本次请求的序号:台账主键 = (session_id, request_index, backend, retry)
        request_index = next_request_index()
        async with self._client.stream("POST", url, json=payload, headers=headers) as resp:
            if resp.status_code != 200:
                body = await resp.aread()
                raise LLMError(f"HTTP {resp.status_code}: {body[:300].decode('utf-8', errors='ignore')}")
            try:
                # 处理 `` 标签（DeepSeek-r1 原生标签格式）
                in_think = False
                think_buf = ""
                async for line in resp.aiter_lines():
                    if cancel_check is not None and cancel_check():
                        break
                    if not line or not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        obj = json.loads(data)
                    except json.JSONDecodeError:
                        continue
                    # 攒 usage 字段 — 必须在 choices 检查之前!
                    # 流式协议最后一条 chunk (MiniMax / OpenAI) 通常是
                    # `{"choices":[], "usage":{...}}` —— 跳 choices 检查会吞掉 usage
                    # 捕获, got_real 永远 False, 状态栏 token 数一直 0。
                    if obj.get("usage"):
                        usage = obj["usage"]
                        if isinstance(usage, dict):
                            # 原样收下, 后面统一 normalize_usage() —— 缓存桶
                            # 的字段名各家不一样, 在这里硬读必然漏。
                            usage_acc.update(usage)
                    choices = obj.get("choices") or []
                    if not choices:
                        continue
                    delta = choices[0].get("delta") or {}

                    # 跳过思考内容（reasoning_content / reasoning 字段）
                    reasoning_chunk = _extract_reasoning_chunk(delta)
                    if reasoning_chunk:
                        # 只丢弃「不 yield 给 UI」，但要留着——
                        # 整轮只吐 reasoning 不吐 content 时可以直接从里面捞答案，
                        # 不必再发一次（重复计费）的请求。
                        reasoning_parts.append(reasoning_chunk)
                        continue

                    # 取 content（只取最终回复）
                    content_chunk = _extract_text_chunk(delta)
                    if not content_chunk:
                        continue
                    saw_content = True

                    # 处理 `` 标签（如果模型把思考塞在 content 里）
                    if in_think:
                        think_buf += content_chunk
                        marker = think_buf.find(THINK_TAG_END)
                        if marker >= 0:
                            rest = think_buf[marker + len(THINK_TAG_END):].lstrip("\n\r ")
                            if rest:
                                yield sanitize_text(rest, is_final=False)
                            in_think = False
                            think_buf = ""
                        continue

                    # 第一次检测到 `` 起始
                    if content_chunk.startswith(THINK_TAG_START):
                        in_think = True
                        think_buf = content_chunk[len(THINK_TAG_START):]
                        # 检查是否在同一 chunk 内闭合
                        marker = think_buf.find(THINK_TAG_END)
                        if marker >= 0:
                            rest = think_buf[marker + len(THINK_TAG_END):].lstrip("\n\r ")
                            if rest:
                                yield sanitize_text(rest, is_final=False)
                            in_think = False
                            think_buf = ""
                        continue

                    yield sanitize_text(content_chunk, is_final=False)
            finally:
                try:
                    await resp.aclose()
                except Exception:  # noqa: BLE001
                    pass

        # usage 归一化 + 落台账 + 抛 usage 事件。
        # 以前 usage_acc 只写不 yield —— 无工具的纯聊天路径
        # (chat_window/worker._StreamWorker 直接调 chat_stream) 收不到任何
        # usage 事件, 状态栏 token 数永远是 0。
        # 事件形状跟 LangChain 那条路径一致: ("meta", {"event": "usage", ...})
        usage = normalize_usage(usage_acc)
        record_usage(usage, backend="lightweight",
                     model=getattr(self.cfg, "model", ""),
                     request_index=request_index)
        usage_event = build_usage_event(usage)

        # 推理模型 fallback
        if not saw_content:
            # 优先复用已经流式收到的 reasoning —— 重发一次是**第二次计费**，
            # 而且慢一倍。整轮只吐 reasoning_content 不吐 content 时，
            # 从思考痕迹里捞出的就是同一个答案。
            answer = _answer_from_reasoning("".join(reasoning_parts))
            if answer and len(answer) <= _MAX_REASONING_ANSWER_CHARS:
                log.info("LLMClient: 流式 content 为空，从 reasoning 提取答案")
                yield answer
                yield usage_event
                return
            # 一个字节都没收到 / 捞出来的只是一整段自述 → 重发一次非流式兜底
            log.info("LLMClient: 流式无有效内容，fallback 到非流式")
            full = await self._fetch_non_streaming(messages)
            if full:
                yield full
        yield usage_event

    async def chat_stream_events(
        self,
        messages: list[dict],
        tools: Optional[list[dict]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
        force_tool_use: bool = False,
        max_tokens: Optional[int] = None,
    ) -> AsyncIterator[tuple[str, object]]:
        """带工具调用支持的流式接口（agent 循环用）。

        Args:
            messages: 对话历史
            tools: 工具 schema 列表
            cancel_check: 取消检查回调
            max_tokens: 本次请求的输出预算上限（None = 用配置里的值）。
                ⚠️ 只在「重问一次」那种补救请求上用：CoT 吃光预算之后，
                重问必须给更多空间，否则重问还是同样的截断。
                不影响 system 消息（system 串逐字节不变，前缀缓存不受影响）。
            force_tool_use: True 时设 tool_choice="required"（OpenAI 协议扩展，
                让模型至少调一个工具）。很多模型（包括国产 LLM）默认行为是
                直接回文本，强制 tool_choice 解决「该调不调」的问题。

                【降级策略】
                服务端不识别 tool_choice="required" 时会返回 4xx。
                此时本方法自动 fallback：
                    用不带 tool_choice 的 payload 重试一次；
                    把"必须调工具"作为 user 提示注入到 messages 末尾
                       （模型至少看到这条提示，命中率大幅提升）。
                整个过程对外只产出一份事件流，调用方无感。
        """
        if is_placeholder_key(self.cfg.api_key):
            raise LLMError("未配置 API Key，请先在 config.yaml 填好 llm.api_key（当前是占位符）")

        url = self.cfg.base_url.rstrip("/") + "/chat/completions"
        # 只有真的指定了 max_tokens 才往下传 —— 老调用方（测试里的 spy 等）
        # 的签名里没有这个参数，硬传会打断它们。
        extra = {"max_tokens": max_tokens} if max_tokens else {}
        # 是否要尝试 force_tool_use（只有第一轮有意义，且只有提供 tools 时才有意义）
        want_force = bool(force_tool_use and tools)

        # 如果开了强制：先尝试 tool_choice="required"，失败则降级（带 user 提示）
        if want_force:
            # 这个模型已经「确认过会忽略 tool_choice」时，直接走 prompt 强制
        # 记忆放在模块级并按模型名区分：这是模型的行为，不是单次请求的
            if _tool_choice_is_ignored(self.cfg.model):
                log.debug("LLMClient: %s 已确认忽略 tool_choice，本轮直接 prompt 强制",
                          self.cfg.model)
                async for ev, data in self._stream_with_force_prompt(
                        url, list(messages), tools, cancel_check, **extra):
                    yield ev, data
                return
            forced_msgs = list(messages)
            async for ev, data in self._stream_with_optional_force(
                    url, forced_msgs, tools,
                    tool_choice="required",
                    cancel_check=cancel_check,
                    **extra):
                yield ev, data
            return

        # 否则走普通路径
        async for ev, data in self._stream_with_optional_force(
                url, list(messages), tools,
                tool_choice=None,
                cancel_check=cancel_check,
                **extra):
            yield ev, data

    async def _stream_with_optional_force(
        self,
        url: str,
        messages: list[dict],
        tools: Optional[list[dict]],
        tool_choice: Optional[str],
        cancel_check: Optional[Callable[[], bool]] = None,
        allow_prompt_fallback: bool = True,
        max_tokens: Optional[int] = None,
    ) -> AsyncIterator[tuple[str, object]]:
        """底层流式调用：tool_choice 不为空时直接用，为空时普通模式。

        当 tool_choice="required" 服务端报错（400/422）：
            自动降级为「不带 tool_choice + 末尾追加 user 强制提示」重试一次。

        当 tool_choice="required" 服务端**不报错**但模型依然回了文字没调工具：
            也降级到 user-prompt 强制（这种 case 是国产模型「忽略 tool_choice 字段」，
            最常见，命中率比 tool_choice 低一些但仍有 80%+）。
        """
        headers = {
            "Authorization": f"Bearer {self.cfg.api_key}",
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
        }
        extra = {"max_tokens": max_tokens} if max_tokens else {}
        full = [ChatMessage(role="system", content=self.system_prompt).__dict__]
        full.extend(messages)
        payload = {
            "model": self.cfg.model,
            "messages": full,
            "temperature": self.cfg.temperature,
            # 补救请求（重问）可以自带更大的输出预算；其余请求用配置值
            "max_tokens": max_tokens or self.cfg.max_tokens,
            "stream": True,
        }
        # 推理强度:仅推理模型支持;非空才带
        effort = getattr(self.cfg, "reasoning_effort", None)
        if effort:
            payload["reasoning_effort"] = effort
        # 让 API 在最后 chunk 返回真实 token usage (miniMax 标准协议
        # 支持, OpenAI 兼容). _build_payload 也加了, 但本方法自己构造
        # payload 不走 _build_payload, 这里要再加一次。
        payload["stream_options"] = {"include_usage": True}
        if tools:
            payload["tools"] = tools
            if tool_choice:
                payload["tool_choice"] = tool_choice

        saw_content = False
        saw_tool_calls = False
        budget = current_request_budget.get()
        if budget is not None:
            forced = bool(tool_choice or (messages and str(messages[-1].get("content", ""))
                                         .startswith("[系统指令]")))
            budget.claim("tool_force" if forced else "model", force=forced)
        try:
            async for ev, data in self._do_stream_request(
                    url, payload, headers, cancel_check):
                if ev == "finish":
                    tc = (data or {}).get("tool_calls") or []
                    saw_tool_calls = bool(tc)
                    if budget is not None:
                        budget.add_tokens(int((data.get("usage") or {}).get("total_tokens") or 0))
                if budget is not None and budget.remaining <= 0:
                    raise RequestBudgetExceeded("本轮模型请求已超时，请稍后重试。")
                yield ev, data
        except LLMError as e:
            # 服务端不支持 tool_choice="required" → 降级
            if tool_choice and _is_tool_choice_unsupported(e):
                log.warning("LLMClient: tool_choice=%r 不被服务端支持（%s），"
                            "降级为 prompt 强制", tool_choice, str(e)[:120])
                async for ev, data in self._stream_with_force_prompt(
                        url, messages, tools, cancel_check, **extra):
                    yield ev, data
                return
            # 其它错误：原样抛
            raise

        # 模型真调了工具 → 强制提示的计数清零（下次再失败重新从 1 开始数）
        if saw_tool_calls:
            self._force_attempts = 0

        if (tool_choice and tools and not saw_tool_calls
                and not (cancel_check and cancel_check())
                and allow_prompt_fallback):
            # 服务端不报错但模型就是没调工具。记下来，下次直接走 prompt 强制
            _note_tool_choice_ignored(self.cfg.model)
            log.warning(
                "LLMClient: tool_choice=%r 服务端接受，但模型仍然没调工具，"
                "二次降级为 user-prompt 强制", tool_choice)
            async for ev, data in self._stream_with_force_prompt(
                    url, messages, tools, cancel_check, **extra):
                yield ev, data

    async def _do_stream_request(
        self,
        url: str,
        payload: dict,
        headers: dict,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> AsyncIterator[tuple[str, object]]:
        """执行一次流式请求，产 (text/finish) 事件。

        关键：区分「思考内容」和「最终回复」——
        - delta.content → 最终回复（yield 给 UI 显示）
        - delta.reasoning_content / delta.reasoning → 推理模型的思考痕迹
          （不 yield 给 UI，但累计到 reasoning_parts 给 Trace 调试用）

        这是国产推理模型（MiniMax-M3 / DeepSeek-R1 / Qwen3.5 等）的常见坑：
        SSE 流里 content 之前会先输出大量 reasoning_content，如果原样输出
        聊天窗口就会显示「嗯，用户说晚上好，我应该友好回复...晚上好主人~」，
        把思考痕迹当正文给主人看 = 体验崩溃。
        """
        saw_content = False
        reasoning_parts: list[str] = []   # 给 Trace 看，不给 UI 看

        # 瞬时故障重试：429 / 5xx / 529 等临时错误重试几次，避免主人看到空气泡
        # 重试只包住「还没吐出任何字节」的阶段，避免内容重复
        last_err: Exception | None = None
        for attempt in range(_TRANSIENT_MAX_ATTEMPTS):
            if attempt:
                budget = current_request_budget.get()
                if budget is not None:
                    budget.claim("transport_retry")
                    if budget.remaining <= _TRANSIENT_BACKOFF_S * attempt:
                        raise RequestBudgetExceeded("本轮模型请求已超时，请稍后重试。")
                await asyncio.sleep(_TRANSIENT_BACKOFF_S * attempt)
            try:
                stream = self._stream_once(url, payload, headers, cancel_check)
                try:
                    while True:
                        budget = current_request_budget.get()
                        try:
                            if budget is not None:
                                if budget.remaining <= 0:
                                    raise RequestBudgetExceeded("本轮模型请求已超时，请稍后重试。")
                                event = await asyncio.wait_for(stream.__anext__(), budget.remaining)
                            else:
                                event = await stream.__anext__()
                        except StopAsyncIteration:
                            break
                        except asyncio.TimeoutError as exc:
                            raise RequestBudgetExceeded("本轮模型请求已超时，请稍后重试。") from exc
                        yield event
                finally:
                    await stream.aclose()
                return
            except LLMError as e:
                if (not _is_transient_llm_error(e)
                        or attempt == _TRANSIENT_MAX_ATTEMPTS - 1):
                    raise
                last_err = e
                log.warning("LLMClient: 瞬时故障（第 %d/%d 次）%s，%.1fs 后重试",
                            attempt + 1, _TRANSIENT_MAX_ATTEMPTS,
                            str(e)[:80], _TRANSIENT_BACKOFF_S * attempt)
        if last_err is not None:
            raise last_err

    async def _stream_once(self, url, payload, headers, cancel_check=None):
        """真正发一次流式请求（不含重试逻辑）。"""
        saw_content = False
        # usage 累加器 — 多个 chunk 里 usage 会重复, 后到的覆盖先到的。
        # 存**原始载荷**, 收完统一 normalize_usage() —— 缓存桶的字段名各家
        # provider 不一样 (cached_tokens / prompt_cache_hit_tokens /
        # cache_read_input_tokens ...), 在这里硬读字段名必然漏。
        usage_acc: dict = {}
        # 台账主键的一部分: 本次请求的序号 (session_id + request_index + backend + retry)
        request_index = next_request_index()
        reasoning_parts: list[str] = []   # 给 Trace 看，不给 UI 看
        async with self._client.stream("POST", url, json=payload, headers=headers) as resp:
            if resp.status_code != 200:
                body = await resp.aread()
                raise LLMError(f"HTTP {resp.status_code}: {body[:300].decode('utf-8', errors='ignore')}")
            content_parts: list[str] = []
            # 原始（**未清洗**）正文：判定「整轮只有思维链」必须用它 ——
            # 清洗管线逐块把 think 块剥掉了，剥完就看不出 CoT-only 了。
            raw_parts: list[str] = []
            # 跨块跟踪 think 块：思维链不许漏进正文（见 _ThinkBlockFilter）
            think_filter = _ThinkBlockFilter()
            tc_acc: dict[int, dict] = {}
            finish_reason = ""
            # 「思维链吃光预算」的早期止损（见上面 OutputBudget 段）：
            # 思维链已经用掉本次预算的一大半、还没吐出任何可见正文 →
            # **停掉这次请求**，剩下的预算不再烧，交给上层用满档重问一次。
            budget = int(payload.get("max_tokens") or 0)
            abort_threshold = load_output_budget().abort_threshold_tokens(budget)
            reasoning_chars = 0
            wasted = False
            try:
                async for line in resp.aiter_lines():
                    if cancel_check is not None and cancel_check():
                        break
                    if wasted:
                        break
                    if (abort_threshold and not content_parts and not tc_acc
                            and _waste_estimate_tokens(
                                think_filter.thinking_chars + reasoning_chars)
                            >= abort_threshold):
                        wasted = True
                        log.warning(
                            "LLMClient: 思维链已占本次预算 %.0f%%（约 %d token）"
                            "且没有可见正文 → 停掉这次请求（止损）",
                            100.0 * _waste_estimate_tokens(
                                think_filter.thinking_chars + reasoning_chars)
                            / max(1, budget),
                            int(_waste_estimate_tokens(
                                think_filter.thinking_chars + reasoning_chars)))
                        break
                    if not line or not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        obj = json.loads(data)
                    except json.JSONDecodeError:
                        continue
                    # 攒 usage 字段 — 必须在 choices 检查之前!
                    # 流式协议最后一条 chunk (MiniMax / OpenAI) 通常是
                    # `{"choices":[], "usage":{...}}` —— 跳 choices 检查会吞掉 usage
                    # 捕获, got_real 永远 False, 状态栏 token 数一直 0。
                    if obj.get("usage"):
                        usage = obj["usage"]
                        if isinstance(usage, dict):
                            # 原样收下, 后面统一 normalize_usage() —— 缓存桶
                            # 的字段名各家不一样, 在这里硬读必然漏。
                            usage_acc.update(usage)
                    choices = obj.get("choices") or []
                    if not choices:
                        continue
                    delta = choices[0].get("delta") or {}

                    # 思考内容（reasoning_content / reasoning）—— 不给 UI，给 Trace
                    reasoning_chunk = (
                        delta.get("reasoning_content")
                        or delta.get("reasoning")
                        or ""
                    )
                    if reasoning_chunk:
                        reasoning_parts.append(reasoning_chunk)
                        reasoning_chars += len(reasoning_chunk)
                        yield ("meta", {"event": "reasoning_delta",
                                        "content": reasoning_chunk})

                    # 最终回复（content）—— 给 UI
                    content_chunk = delta.get("content") or ""
                    if content_chunk:
                        saw_content = True
                        raw_parts.append(content_chunk)
                        # 先跨块剥掉思维链，再做流式安全清洗
                        # （完整文本的最终规范在 finish.content）
                        visible_chunk = think_filter.feed(content_chunk)
                        if not visible_chunk:
                            continue
                        clean = sanitize_text(visible_chunk, is_final=False)
                        if not clean:
                            continue
                        content_parts.append(clean)
                        yield ("text", clean)

                    # tool_calls 增量
                    for tc in delta.get("tool_calls") or []:
                        idx = tc.get("index", 0)
                        acc = tc_acc.setdefault(
                            idx, {"id": "", "name": "", "arguments": ""})
                        if tc.get("id"):
                            acc["id"] = tc["id"]
                        fn = tc.get("function") or {}
                        if fn.get("name"):
                            acc["name"] = fn["name"]
                        if fn.get("arguments"):
                            acc["arguments"] += fn["arguments"]
                    if choices[0].get("finish_reason"):
                        finish_reason = choices[0]["finish_reason"]
            finally:
                try:
                    await resp.aclose()
                except Exception:  # noqa: BLE001
                    pass

            # 流结束：把还挂着的尾巴（半个标签之类）交出来
            tail = think_filter.flush()
            if tail:
                clean = sanitize_text(tail, is_final=False)
                if clean:
                    content_parts.append(clean)
                    yield ("text", clean)

            tool_calls = [tc_acc[i] for i in sorted(tc_acc)]
            # ⚠️ 被止损的请求不走「从思维链里捞答案」那条路：
            #    思维链是在中途被掐断的，捞出来的只会是半句胡话。
            if not saw_content and not tool_calls and not wasted:
                # 模型整轮只吐 reasoning 不吐 content → 直接从已收到的思考痕迹
                # 里捞答案，**不再重发一次请求**（那是第二次计费）。
                full_text = _answer_from_reasoning("".join(reasoning_parts))
                if full_text and len(full_text) <= _MAX_REASONING_ANSWER_CHARS:
                    yield ("text", full_text)
                    content_parts.append(full_text)
                else:
                    # 流式一个字节都没吐（丢包）→ 才重发一次非流式兜底。
                    # 用完整的 payload（含 system 消息），不切 [1:]——
                    # 否则重试时人设 / 中文约束 / 工具规则全丢了。
                    fallback_payload = {
                        k: v for k, v in payload.items()
                        if k not in ("tools", "tool_choice")
                    }
                    full_text = await self._fetch_non_streaming_payload(
                        fallback_payload)
                    if full_text:
                        yield ("text", full_text)
                        content_parts.append(full_text)
            # finish 事件带上 reasoning（如果非空）→ 上层可选择写到 Trace。
            # content 做一次最终规范（is_final=True）：保证任何不经过上层
            # _on_done 的消费方（子 agent / 路由之外的文本出口）拿到的也是干净文本。
            final_content = sanitize_text("".join(content_parts), is_final=True)
            # usage 归一化（多了缓存命中 / 未命中 / 写入三个桶）+ 落台账。
            # 形状跟 chat_stream 和 LangChain 那条路径完全一致。
            usage = normalize_usage(usage_acc)
            if wasted and not usage.get("got_real"):
                # 被止损的请求拿不到 API 的 usage（流被掐断了）：
                # 用收到的字符数估一个值记进台账 —— 省下来的钱要看得见。
                est = int(_waste_estimate_tokens(
                    think_filter.thinking_chars + reasoning_chars
                    + sum(len(c) for c in content_parts)))
                usage["completion_tokens"] = est
                usage["total_tokens"] = usage.get("prompt_tokens", 0) + est
            record_usage(usage, backend="lightweight",
                         model=getattr(self.cfg, "model", ""),
                         request_index=request_index)
            # 「整轮只有思维链、主人看不到任何答案」→ 交给上层重问一次。
            # 原因：CoT 的 token 计入 max_tokens，CoT 过长会把输出预算吃光，
            # 整条回复被截断（清洗管线把 CoT 剥光后什么都不剩）。
            # ⚠️ 工具调用轮**不算**：那一轮正文本来就该是空的。
            # ⚠️ 被止损的请求**也算** CoT-only：它正是「光思考不出答案」的现场，
            #    上层要靠这个标记用满档重问一次。
            cot_only = (not tool_calls) and (
                wasted or is_cot_only_reply("".join(raw_parts)))
            yield ("finish", {
                "reason": finish_reason,
                "tool_calls": tool_calls,
                "content": final_content,
                "reasoning": "".join(reasoning_parts),   # 给 Trace 用，不给 UI
                # API 返回的真实 token usage (got_real=True 时) — chat_window
                # 用这个在状态栏精确显示, 不再走 "字符数 / 4" 粗估。某些 API
                # (老 ollama / 本地) 不返 usage, got_real=False, 上层 fallback
                "usage": usage,
                "cot_only": cot_only,
                # 本次请求是不是被「早期止损」掐断的（思维链吃光预算）
                "wasted": wasted,
            })

    async def _stream_with_force_prompt(
        self,
        url: str,
        messages: list[dict],
        tools: Optional[list[dict]],
        cancel_check: Optional[Callable[[], bool]] = None,
        max_tokens: Optional[int] = None,
    ) -> AsyncIterator[tuple[str, object]]:
        """降级路径：去掉 tool_choice，在 messages 末尾追加 user 强制提示。

        这条 user 提示会显著提升国产模型「看到 tools 但仍然直接回文本」
        时的工具调用命中率。

        提示里带「第 N 次」标记：让重试的请求与上一次**真正不同**
        （否则就是同一个请求重复发，既费钱又慢）。
        """
        extra = {"max_tokens": max_tokens} if max_tokens else {}
        self._force_attempts += 1
        attempt = self._force_attempts
        forced = list(messages)
        forced.append({
            "role": "user",
            "content": (
                "[系统指令] 你**必须**调用上面 schema 里列出的工具来完成用户的需求，"
                "**禁止**只用文本回复。请在这次响应里调用至少一个工具。"
                "如果用户的要求不止一个，就在**同一次响应里把所有需要的工具都发出来**。"
                + (
                    f"（这是第 {attempt} 次要求：上一次你仍然只用文字回答了，"
                    f"这次请直接发出工具调用，不要再输出任何说明文字。）"
                    if attempt > 1 else ""
                )
            ),
        })
        async for ev, data in self._stream_with_optional_force(
                url, forced, tools,
                tool_choice=None,
                cancel_check=cancel_check,
                **extra):
            yield ev, data

    async def chat_once(self, messages: list[ChatMessage]) -> str:
        parts: list[str] = []
        async for tok in self.chat_stream(messages):
            parts.append(tok)
        return "".join(parts)


#  工具调用意图识别（轻量级正则判定，用于自动开启 force_tool_use）
# 命中后第一轮强制调工具




# 否定词：出现在动作词之前的一个小窗口里就算数
# 紧邻匹配会漏掉「不用设提醒」（触发词在「提醒」上，前面是「不用设」）
# 放在动作词后面的不算否定——「提醒我别忘了带伞」是提醒的内容，仍要设提醒






# 「要做一件事」的动词信号（保守，宁可少算也不要多数）


def _is_transient_llm_error(err: Exception) -> bool:
    """这个 LLMError 是「等一下就好」还是「再试也没用」。

    MiniMax 集群繁忙时返回 HTTP 529（{"type":"overloaded_error"}），必须重试。
    400/401/404 等重试多少次都一样，不重试。
    """
    msg = str(err) if err else ""
    for code in _TRANSIENT_STATUS:
        if f"HTTP {code}" in msg:
            return True
    return False


def _is_tool_choice_unsupported(err: Exception) -> bool:
    """LLMError 是否由 tool_choice 不被支持引起。

    经验性判定：
        - HTTP 400 / 422 / 500
        - 错误正文里出现 "tool_choice"、"unsupported"、"unknown"、
          "invalid_request" 等关键词
    """
    msg = str(err) if err else ""
    if "HTTP 400" in msg or "HTTP 422" in msg or "HTTP 500" in msg:
        lowered = msg.lower()
        if any(k in lowered for k in (
                "tool_choice", "tool choice", "unsupported", "unknown",
                "invalid_request", "unsupported value", "not support",
                "不支持", "未知参数")):
            return True
    return False
