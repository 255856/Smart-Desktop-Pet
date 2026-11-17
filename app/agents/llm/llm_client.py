"""大模型客户端（OpenAI 兼容协议，支持流式 + 推理模型 + Ollama + 中文清洗）。"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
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
THINK_TAG_START = "<think>"
THINK_TAG_END = "</think>"


class ThinkBlockFilter:
    """跨 chunk 的 <think>…</think> 过滤器：思维链不许漏进正文。

    为什么必须有状态（实测出来的坑）
    ------------------------------------------
    MiniMax-M3 的思维链是**跨好几个 SSE delta** 的英文正文。
    单块清洗里的 `<think>.*$` 规则只能剥掉「带开标签的那一块」，
    后面的 CoT 块里根本没有标签 → 原样漏进正文。
    平时靠「句级清洗」把英文句子删掉，看不出来；
    但**输出预算被 CoT 吃光、回复在 CoT 中间被截断**时，
    中英文碎片会混在同一句里 → 主人直接看到中英混杂的垃圾
    （实测：'Theyask "是不是哪里写错了". Need perhapsaskforcode?本身不会卡死…'）。

    chat_stream()（纯聊天那条路径）早就有同款状态机；
    这里给事件流这条路径（_stream_once，agent 循环走的就是它）补上。
    """

    _OPEN = "<think>"
    _CLOSE = "</think>"

    def __init__(self) -> None:
        self._in_think = False
        self._buf = ""      # 还没判定归属的尾巴
        #: 被思维链吃掉的字符数（早期止损的判据用）
        self.thinking_chars = 0

    @staticmethod
    def _partial_tail(buf: str, tag: str) -> int:
        """buf 末尾有多长的「半个标签」要留住（等下一块拼上）。

        标签可能被 SSE delta 切开（「<thi」+「nk>」），
        这种半截必须留着，否则整段 CoT 会漏进正文。
        """
        for k in range(min(len(tag) - 1, len(buf)), 0, -1):
            if buf.endswith(tag[:k]):
                return k
        return 0

    def feed(self, chunk: str) -> str:
        """吃进一个 chunk，返回「这段里该给主人看的部分」。"""
        self._buf += chunk
        out: list[str] = []
        while True:
            if self._in_think:
                idx = self._buf.find(self._CLOSE)
                if idx < 0:
                    # 还没闭合：留够「半个闭标签」的尾巴，其余丢掉
                    keep = self._partial_tail(self._buf, self._CLOSE)
                    # 这段被丢掉的就是思维链 —— 记下来（止损判据）
                    self.thinking_chars += len(self._buf) - keep
                    self._buf = self._buf[-keep:] if keep else ""
                    break
                self._buf = self._buf[idx + len(self._CLOSE):]
                self._in_think = False
                continue
            idx = self._buf.find(self._OPEN)
            if idx < 0:
                # 可能只有半个开标签（「<thi」+「nk>」）→ 留住尾巴等下一块
                keep = self._partial_tail(self._buf, self._OPEN)
                if keep:
                    out.append(self._buf[:-keep])
                    self._buf = self._buf[-keep:]
                else:
                    out.append(self._buf)
                    self._buf = ""
                break
            out.append(self._buf[:idx])
            self._buf = self._buf[idx + len(self._OPEN):]
            self._in_think = True
        return "".join(out)

    def flush(self) -> str:
        """流结束时把还挂着的尾巴交出去（还在 CoT 里就不给主人看）。"""
        tail, self._buf = self._buf, ""
        if self._in_think:
            self.thinking_chars += len(tail)
            return ""
        return tail


#: 旧名保留（内部用过）—— 两条后端现在都直接用公开名 ThinkBlockFilter
_ThinkBlockFilter = ThinkBlockFilter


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
MAX_COT_ONLY_RETRIES = 1

#: 重问时给模型的提示：上一条回复只有思维链，主人什么都没看到
COT_ONLY_RETRY_HINT = (
    "（上一条回复的思考过程太长被截断了，主人什么都没看到。"
    "请直接用简体中文给出最终答复，最多 3 句，不要输出思考过程。）"
)

#: 重问时在 assistant 位置留的标记。
#: ⚠️ 不把整段思维链回灌给模型：回灌会诱发它继续写思维链，还白烧 prompt token。
COT_ONLY_RETRY_MARK = "（上一条回复只有思考过程，没有可见内容）"

#: 重问时给模型的提示：上一条回复被截断，主人只看到半句话
TRUNCATED_RETRY_HINT = (
    "（上一条回复被截断了，主人只看到半句话。"
    "请用简体中文把答案说完整，最多 3 句，不要输出思考过程。）"
)

#: 重问时在 assistant 位置留的标记（截断那条）
TRUNCATED_RETRY_MARK = "（上一条回复被截断了，没有说完）"

#: 重问时的输出预算：原预算已经被 CoT 吃光了，重问必须给更多空间，
#: 否则重问还是同样的截断（实测 1024 → 4096 才有意义）。
#: ⚠️ 只作用在**这一次**重问请求上，其它请求的预算不变（成本可控）。
COT_ONLY_RETRY_MAX_TOKENS = 4096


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
OUTPUT_BUDGET_SECTION = "output_budget"

#: 场景档位名（短闲聊 / 普通问题 / 长回答或工具密集）
SCENE_SHORT = "short"
SCENE_MEDIUM = "medium"
SCENE_LONG = "long"


@dataclass(frozen=True)
class OutputBudget:
    """输出侧预算配置（值来自 companion_config.yaml 的 output_budget 段）。"""

    #: 任何场景的下限：一句普通短回复（连同它那份思维链）必须装得下
    floor: int = 512
    #: 短闲聊
    short: int = 1024
    #: 普通问题
    medium: int = 2048
    #: 长回答 / 工具密集（满档）
    long: int = 4096
    #: 主人这句话 ≤ 这么多字且不需要工具 → short 档
    short_input_chars: int = 24
    #: 主人这句话 ≥ 这么多字 → long 档
    long_input_chars: int = 80
    #: 「思维链吃光预算」的早期止损开关
    waste_abort_enabled: bool = True
    #: 止损线：思维链占本次预算的多少比例
    waste_abort_ratio: float = 0.6
    #: 止损线的下限（token）：小额请求别被误杀
    waste_abort_min_tokens: int = 200
    #: 思维链字符数 → token 的粗估系数（实测中位 4.0，取保守值）
    chars_per_token: float = 3.5

    def budget_for(self, scene: str) -> int:
        """场景 → 本次请求的输出预算（永远 ≥ floor）。"""
        table = {SCENE_SHORT: self.short, SCENE_MEDIUM: self.medium,
                 SCENE_LONG: self.long}
        return max(self.floor, int(table.get(scene, self.medium)))

    def classify(self, text: str, needs_tools: bool = False) -> str:
        """主人这一句 → 场景档位。

        只看两件事：**要不要调工具**（工具那一轮最容易长篇思考）、
        **这句话有多长**。不猜模型要写多少字。
        """
        n = len((text or "").strip())
        if needs_tools:
            return SCENE_LONG
        if n >= self.long_input_chars:
            return SCENE_LONG
        if n <= self.short_input_chars:
            return SCENE_SHORT
        return SCENE_MEDIUM

    def abort_threshold_tokens(self, max_tokens: int) -> int:
        """止损线（token）：思维链占本次预算这么多就算「光思考不出答案」。

        0 = 不止损（开关关着，或这次请求没有预算上限）。
        """
        if not self.waste_abort_enabled or max_tokens <= 0:
            return 0
        return max(self.waste_abort_min_tokens,
                   int(max_tokens * self.waste_abort_ratio))


def _read_output_budget_section() -> dict:
    """读 companion_config.yaml 的 output_budget 段（只读，不改）。

    走 yaml 原文：companion_config 的 dataclass 会丢掉没登记的字段
    （跟 app/agents/runtime/compaction.py 读 context_compaction 段一个路子）。
    加载顺序跟它一致：用户覆盖表 > 仓库默认表。
    """
    try:
        from app.core.configuration import companion_config as cc
    except Exception as e:  # noqa: BLE001 - 配置读不到不影响聊天
        log.debug("读输出预算配置失败（companion_config 不可用）：%s", e)
        return {}
    try:
        base = cc._read_yaml(cc._default_yaml_path()) or {}
        user = cc._read_yaml(cc._user_yaml_path()) or {}
        merged = cc._merge(base, user)
    except Exception as e:  # noqa: BLE001
        log.warning("读输出预算配置失败：%s", e)
        return {}
    block = merged.get(OUTPUT_BUDGET_SECTION)
    return block if isinstance(block, dict) else {}


_cached_output_budget: Optional[OutputBudget] = None


def _int_field(block: dict, key: str, fallback: int, low: int = 1) -> int:
    try:
        value = int(block.get(key, fallback))
    except (TypeError, ValueError):
        return fallback
    return value if value >= low else fallback


def _float_field(block: dict, key: str, fallback: float,
                 low: float, high: float) -> float:
    try:
        value = float(block.get(key, fallback))
    except (TypeError, ValueError):
        return fallback
    if value != value:            # NaN
        return fallback
    return max(low, min(high, value))


def load_output_budget(*, force: bool = False) -> OutputBudget:
    """读输出预算配置（进程内缓存；force=True 强制重读 yaml）。"""
    global _cached_output_budget
    if _cached_output_budget is not None and not force:
        return _cached_output_budget
    block = _read_output_budget_section()
    defaults = OutputBudget()
    abort = block.get("waste_abort") or {}
    if not isinstance(abort, dict):
        abort = {}
    enabled = abort.get("enabled", defaults.waste_abort_enabled)
    if isinstance(enabled, str):
        enabled = enabled.strip().lower() in ("1", "true", "yes", "on")
    _cached_output_budget = OutputBudget(
        floor=_int_field(block, "floor", defaults.floor),
        short=_int_field(block, "short", defaults.short),
        medium=_int_field(block, "medium", defaults.medium),
        long=_int_field(block, "long", defaults.long),
        short_input_chars=_int_field(block, "short_input_chars",
                                     defaults.short_input_chars, low=0),
        long_input_chars=_int_field(block, "long_input_chars",
                                    defaults.long_input_chars, low=0),
        waste_abort_enabled=bool(enabled),
        waste_abort_ratio=_float_field(abort, "ratio",
                                       defaults.waste_abort_ratio, 0.05, 1.0),
        waste_abort_min_tokens=_int_field(abort, "min_tokens",
                                          defaults.waste_abort_min_tokens,
                                          low=0),
        chars_per_token=_float_field(abort, "chars_per_token",
                                     defaults.chars_per_token, 1.0, 20.0),
    )
    return _cached_output_budget


def _waste_estimate_tokens(think_chars: int) -> float:
    """思维链字符数 → token 的粗估（早期止损的判据用）。

    实测 MiniMax-M3 的英文思维链约 4 字符/token（中位 3.98，p25 3.26），
    配置里取 3.5 这个保守系数 —— 宁可早停一点，也不要把预算烧光。
    """
    cfg = load_output_budget()
    return think_chars / max(1.0, cfg.chars_per_token)


def resolve_output_budget(text: str, needs_tools: bool = False,
                          *, force: bool = False) -> int:
    """主人这一句 → 本次请求该用的输出预算（token）。

    这是「按场景分档」的唯一入口：短闲聊拿小档，长回答/工具密集拿满档。
    """
    cfg = load_output_budget(force=force)
    return cfg.budget_for(cfg.classify(text, needs_tools))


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
_EMOTION_WORDS = (
    "happy|sad|angry|surprised|scared|confused|shy|proud|thinking|talking|love|skip"
)
# 任意位置的完整情绪标签
_EMOTION_TAG_ANY_RE = re.compile(
    r"\s*\[(?:" + _EMOTION_WORDS + r")\]\s*", re.IGNORECASE)
# 未闭合的情绪标签（流式截断 / 模型漏写右括号）
_EMOTION_TAG_OPEN_RE = re.compile(
    r"\s*\[(?:" + _EMOTION_WORDS + r")\s*$", re.IGNORECASE)
# 孤立的 think 结束标签（起始标签已在更早 chunk 剥离）
_THINK_CLOSE_TAG_RE = re.compile(r"</think\s*>", re.IGNORECASE)

# 句子切分（保留分隔符）
_SENT_SPLIT_RE = re.compile(r"([。！？!?\n]+)")


def sanitize_text(text: str, *, is_final: bool = True,
                  grounded_texts: tuple[str, ...] = ()) -> str:
    """清洗 LLM 输出：去思考痕迹 + 多余空白 + 兜底剥离低中文占比段。

    **不再剥离 emoji / 装饰符号**（回复里带表情才像人发的）。
    ⚠️ TTS 走独立管线（app/modules/voice/voice.py），这里改不动音色 / 韵律。

    Args:
        text: 待清洗文本
        is_final: True 表示这是一段完整的最终回复（流式累积完或非流式结果）；
                  此时启用「全文本 CJK 占比 < 15% 则整段丢弃」的兜底。
                  False 表示这是一段流式 chunk（部分内容），不做占比兜底，
                  否则单段 chunk 几乎必然被丢弃，导致流式 / langchain_agent 文本丢失。

    低中文占比被整段丢弃时，调用方（AgentLoop）应据此**重试一次**再走兜底，
    判据见 is_low_cjk_reply()。
    """
    if not text:
        return text
    # 推理段 <think>...</think>（含未闭合 / 孤立结束标签）
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL)
    text = re.sub(r"<think>.*$", "", text, flags=re.DOTALL)
    text = _THINK_CLOSE_TAG_RE.sub("", text)
    # 情绪标签（仅最终阶段；流式 chunk 不剥，单 chunk 可能是被拆开的）
    if is_final:
        text = _EMOTION_TAG_ANY_RE.sub(" ", text)
        text = _EMOTION_TAG_OPEN_RE.sub("", text)
    protected = {}
    if grounded_texts:
        sources = [re.sub(r"\s+", " ", source) for source in grounded_texts if source]
        paragraphs = text.split("\n\n")
        for index, paragraph in enumerate(paragraphs):
            candidate = paragraph.strip()
            literal = candidate.strip('`"\'“”‘’。.!！ ')
            if (literal and len(candidate) <= 200 and "\n" not in candidate
                    and _cjk_ratio(candidate) < _LOW_CJK_RATIO
                    and any(literal in source for source in sources)):
                token = f"【核实内容{index}】"
                while token in text:
                    token = token.replace("】", "甲】")
                protected[token] = candidate if is_final else paragraph
                paragraphs[index] = token
        text = "\n\n".join(paragraphs)
    # emoji 与装饰符号：**不再剥离**
    #    旧行为全局删 emoji，回复因此「不像人发的」。
    #    ⚠️ TTS 是独立管线（app/modules/voice/voice.py），这里不碰音色 / 韵律。
    # 括号 / 规划 / 元描述：**不再改写模型散文**（删掉整族正则）
    # 收紧空白
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n[ \t]+", "\n", text)
    # 最终阶段：只删模型工件（schema 回显行 + 英文 CoT 句），不改人话
    if is_final:
        text = _strip_internal_checklist(text)
        prev_text = None
        while prev_text != text:
            prev_text = text
            text = _strip_meta_by_sentence(text)
    # 多余空行收紧
    text = re.sub(r"\n{3,}", "\n\n", text)
    # 低中文占比段落剥离
    text = _drop_leading_low_cjk_paragraphs(text)
    text = _drop_low_cjk_paragraphs(text)
    # 终极兜底：清洗后整段中文占比 < 15% → 整体丢弃
    #    ⚠️ 这里不再「静默丢掉」整条回复
    #    调用方（AgentLoop）用 is_low_cjk_reply() 判定后**重试一次**，仍失败才走兜底。
    cleaned = text.strip() if is_final else text
    if is_final and cleaned:
        body_for_ratio = _EMOTION_TAG_ANY_RE.sub("", cleaned).strip()
        if (_cjk_ratio(body_for_ratio) < _LOW_CJK_RATIO
                and not _is_numeric_answer(body_for_ratio)):
            return ""
    for token, literal in protected.items():
        cleaned = cleaned.replace(token, literal)
    return cleaned


def _strip_internal_checklist(text: str) -> str:
    """剥掉模型回显的工具执行结果行（如「1. get_weather（成功）：广州 晴 33度」）。

    这里只剩**一种**删行规则 —— 把工具调用的 schema 结果原样复述
    这种行不可能出现在人话里，属于纯模型工件。
    按「内部过程词」整行删的 _INTERNAL_VOCAB_RE，以及按句删工具独白的
    _NARRATION_SENT_RE，已随过度清洗的那族正则一起删除：它们连
    「主人要求：明天早点叫我」这种人话都会当核对清单吃掉。
    """
    if not text:
        return text
    keep = [line for line in text.split("\n")
            if not _SCHEMA_ECHO_LINE_RE.match(line)]
    return "\n".join(keep)


# 行首序号（1. / 1) / 1、/ 第1点）—— schema 回显行判定用
_LINE_INDEX_RE = r"^\s*(?:\d{1,2}\s*[.、)）]|[（(]\d{1,2}[)）]|第\s*\d{1,2}\s*[点项步])"
# 「工具名（成功）」「工具名（失败）：…」这种 schema 结果回显
_SCHEMA_ECHO_LINE_RE = re.compile(
    _LINE_INDEX_RE + r"\s*[A-Za-z_][A-Za-z0-9_]{1,30}\s*[（(]\s*(?:成功|失败|已取消)\s*[)）]",
    re.UNICODE)


#: 中文占比低于该值 → 判定「这条回复几乎不是中文」（清洗后会被整段丢弃）
_LOW_CJK_RATIO = 0.15


def _is_numeric_answer(text: str) -> bool:
    """数字或算式属于有效答案，不按中文占比过滤。"""
    return bool(re.search(r"\d", text) and re.fullmatch(
        r"[\d\s+\-−*/×÷=≠≈<>≤≥.,，。:：%％()（）\[\]{}^√π]+", text))


def _cjk_ratio(text: str) -> float:
    """文本段里中日韩字符的占比（区分英文 CoT 与中文正文）。"""
    if not text:
        return 0.0
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff"
              or "\u3040" <= ch <= "\u30ff")
    return cjk / len(text)


def is_low_cjk_reply(text: str) -> bool:
    """这条回复是不是「几乎全是英文 / 乱码」。

    清洗管线对这类文本会**整段丢弃**（中文占比 < 15%）
    丢完等于把主人的话弄没了。调用方（AgentLoop）据此判定：
    **重试一次**，重试仍失败才走空回复兜底。

    Args:
        text: 模型原始输出（未经清洗）

    Returns:
        True = 中文占比过低，应当重试；False = 正常（或本来就是空的）
    """
    if not text:
        return False
    body = _EMOTION_TAG_ANY_RE.sub("", text).strip()
    if not body:
        return False
    return _cjk_ratio(body) < _LOW_CJK_RATIO and not _is_numeric_answer(body)


#: 判定「原文里出现过思维链标签」用（开标签 / 闭标签都算）
_THINK_ANY_RE = re.compile(r"</?think\s*>", re.IGNORECASE)


def is_cot_only_reply(text: str) -> bool:
    """这条回复是不是「只有思维链（CoT），主人看不到任何答案」。

    MiniMax-M3 把英文思维链以 <think>...</think> 塞在
    message.content 里，而 **CoT 的 token 计入 max_tokens**。
    CoT 一旦比输出预算还长，整条回复就在 CoT 中间被截断 ——
    清洗管线把 CoT 剥光之后什么都不剩，主人只看到兜底话术。

    判据（跟 is_low_cjk_reply 同一层语义，只是判的是「有没有可见正文」）：
      原文非空 —— 模型确实吐了东西；
      原文里出现过 think 标签 —— 不是普通英文回复（那种走低中文占比重试）；
      剥掉 think 块之后**没有可见正文**。

    ⚠️ 必须传**原始**输出：清洗管线逐块剥 think 块，传清洗后的文本
    永远判不出来（这正是这个 bug 当初漏网的原因）。

    Args:
        text: 模型原始输出（未经清洗）

    Returns:
        True = 只有思维链、主人看不到答案；False = 有可见正文 / 不是 CoT
    """
    if not text or not text.strip():
        return False
    if not _THINK_ANY_RE.search(text):
        return False
    visible = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL)
    visible = re.sub(r"<think>.*$", "", visible, flags=re.DOTALL)
    visible = _THINK_CLOSE_TAG_RE.sub("", visible)
    return not visible.strip()


def _drop_leading_low_cjk_paragraphs(text: str) -> str:
    """剥离开头的低中文占比段落。

    推理模型的英文 CoT 会以纯文本漏进正文，且常不带 <think> 标签，
    正则无法匹配，只能按段落中文占比判定：
    首段 CJK 占比 < 15% 且后续存在占比 ≥ 30% 的段落时，
    连续剥离开头的低占比段。中文正文（占比通常 > 60%）与纯英文回复均不受影响。
    """
    paras = text.split("\n\n")
    if len(paras) < 2:
        return text
    ratios = [_cjk_ratio(p) for p in paras]
    if ratios[0] >= 0.15 or _is_numeric_answer(paras[0]):
        return text
    if not any(r >= 0.3 for r in ratios[1:]):
        return text
    i = 0
    while i < len(paras) and ratios[i] < 0.15 and not _is_numeric_answer(paras[i]):
        i += 1
    return "\n\n".join(paras[i:]).strip()


def _drop_low_cjk_paragraphs(text: str, threshold: float = 0.3) -> str:
    """剥离任何占比低于 threshold 的段落（尾部工具独白兜底）。

    开头段已在 _drop_leading_low_cjk_paragraphs 中剥离；本函数处理
    夹在中文段落之间或结尾的低中文占比段（Ollama/MiniMax 等推理模型常把工具
    名称、URL 等英文夹杂在尾部）。
    """
    paras = text.split("\n\n")
    if len(paras) < 2:
        return text
    kept = [p for p in paras if _cjk_ratio(p) >= threshold or _is_numeric_answer(p)]
    return "\n\n".join(kept).strip()


def _is_pollution_sentence(core: str) -> bool:
    """这个句子单元是不是**模型工件**（英文 CoT 漏进了可见正文）。

    只留「英文为主的句子」这一条判据。它是推理模型的英文思维链
    没带 <think> 标签、直接黏进正文的产物 —— 是模型工件，不是人话。
    「工具独白 / 规划复述 / 规则复读」这些**猜意图**的判据已随正则族删除：
    它们连「主人说今天会下雨」「不要用那个杯子啦」都会当独白删掉。
    """
    cjk = sum(1 for ch in core if "\u4e00" <= ch <= "\u9fff")
    ascii_letters = sum(1 for ch in core if ch.isascii() and ch.isalpha())
    return ascii_letters > 10 and cjk / max(1, ascii_letters + cjk) < 0.15


def _strip_leading_english_prefix(core: str) -> str:
    """句首若为一段较长英文（CoT 碎片），其后紧跟中文回答，剥掉英文前缀。

    处理英文 CoT 与中文回答黏在同一句（无句号分隔）的情况，如
    "- The story involves ... old friend搜到啦~……"。
    阈值要求英文前缀 ≥ 15 个字母且 ≥ 3 个英文单词，避免误伤
    "VS Code 打开了吗"、"打开 VS Code 和 Chrome" 等正常中英混排。
    """
    n = len(core)
    k = 0
    while k < n and not ("\u4e00" <= core[k] <= "\u9fff"):
        k += 1
    if k == 0 or k >= n:
        return core   # 本来就中文开头，或整句无中文（交给英文占比判定）
    prefix = core[:k]
    letters = sum(1 for ch in prefix if ch.isascii() and ch.isalpha())
    words = len(re.findall(r"[A-Za-z']+", prefix))
    if letters >= 15 and words >= 3:
        rest = core[k:].strip()
        if rest:
            return rest
    return core


def _strip_meta_by_sentence(text: str) -> str:
    """逐句丢掉模型工件（英文 CoT 句），其余句子**原样**保留。

    之后这里只做两件事
      - 英文 CoT 碎片与中文回答黏在同一句时，剥掉句首英文前缀；
      - 整句都是英文 CoT 的，整句丢掉。
    不再按关键词猜「这句是不是工具独白 / 规划 / 复述 / 规则复读」——
    那是改写模型写出来的散文（「让我看看。」曾被整句删掉）。
    """
    parts = _SENT_SPLIT_RE.split(text)
    out: list[str] = []
    for i in range(0, len(parts), 2):
        body = parts[i]
        sep = parts[i + 1] if i + 1 < len(parts) else ""
        core = body.strip()
        if not core:
            continue
        core = _strip_leading_english_prefix(core)
        if not core:
            continue
        if _is_pollution_sentence(core):
            continue
        out.append(core + sep)
    return "".join(out)


# LLMError 已迁移到 app.core.errors —— 这里 re-export 以保持向后兼容
from app.core.errors import LLMError  # noqa: E402, F401


@dataclass
class ChatMessage:
    role: str
    # content 可以是普通字符串,也可以是 multimodal list[dict]
    # (OpenAI 风格: [{type: text|text, ...}, {type: image_url, ...}])
    content: object


def _extract_text_chunk(delta: dict) -> str:
    """从 SSE delta 里拿正文（只拿最终回复 content，不拿 reasoning）。

    注意：**永远不**回退到 reasoning_content / reasoning。
    推理模型的思考内容不应该作为正文 yield 给用户。
    如果 content 为空但 reasoning 有内容，返回空字符串。
    """
    return delta.get("content") or ""


def _extract_reasoning_chunk(delta: dict) -> str:
    """从 SSE delta 里拿推理模型的思考内容（reasoning_content / reasoning）。"""
    return (
        delta.get("reasoning_content")
        or delta.get("reasoning")
        or ""
    )


def _answer_from_reasoning(reasoning: str) -> str:
    """从推理模型的思考痕迹里捞最终答案。

    推理模型（DeepSeek-R1 / MiniMax-M3 等）有时整轮只吐 reasoning_content
    而不吐 content。这时**不需要重发一次请求**（那是第二次计费），
    直接从已经收到的思考痕迹里取答案即可。

    取法：优先取最后一段（模型习惯把答案写在思考末尾）；
    太长（> 300 字，说明不是答案段）就整段返回，交给上层 sanitize。
    """
    reasoning = reasoning or ""
    if not reasoning:
        return ""
    idx = reasoning.rfind("\n\n")
    if idx > 0:
        tail = reasoning[idx + 2:].strip()
        if tail and len(tail) < 300:
            return sanitize_text(tail)
    return sanitize_text(reasoning)


# 从思考痕迹里捞出来的答案，最长多少字才算「答案」而不是「整段自述」
_MAX_REASONING_ANSWER_CHARS = 300


def _build_full_system_prompt(persona: str) -> str:
    """拼装最终 system 字符串（唯一拼装点 = 共享层）。

    这里只拿到「人设 + 上游注入的会话上下文」；中文输出约束 / 说话方式 /
    任务执行协议 / 防幻觉基线 / 长度策略 / style guide / 项目文档+skills
    全部由 app.agents.prompting.prompt_layer 统一拼 —— 两个后端因此发出**逐字节相同**
    system 字符串。

    ⚠️ 工具手册（【工具解锁】等级提示）需要工具注册表 + 当前等级，
    LLMClient 拿不到 —— ReAct 后端在起跑前用同一套共享层函数重拼一次
    （见 app/agents/runtime/agent.py 的 AgentLoop.assemble_system_prompt）。
    """
    return build_system_prompt(
        persona=persona or "",
        style_guide=load_style_guide(),
        tool_handbook="",
        dynamic=build_dynamic_block(),
    )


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


def build_dynamic_context(state=None, now=None, query: str = "") -> str:
    """构造本轮易变上下文：当前时间 + 桌宠实时状态 + 状态策略 + 召回的记忆。

    真正的拼装在共享层（app.agents.prompting.prompt_layer.build_turn_context）
    这里保留旧名 —— brain_controller / chat_window / langchain_agent 都 import 它。

    state: 可选的 PetState（有 stats_summary 就附上实时状态）
    now:   可选的 datetime（测试用；默认取当前时间）
    query: 本轮主人说的话（决定召回哪些长期记忆）
    """
    return build_turn_context(state=state, now=now, query=query)


def _msg_role(msg) -> str:
    """取消息的 role —— dict / ChatMessage 两种形状都认。"""
    if isinstance(msg, dict):
        return str(msg.get("role") or "")
    return str(getattr(msg, "role", "") or "")


def _msg_content(msg) -> str:
    """取消息的 content（字符串化）—— dict / ChatMessage 两种形状都认。"""
    if isinstance(msg, dict):
        content = msg.get("content")
    else:
        content = getattr(msg, "content", "")
    return content if isinstance(content, str) else ""


def is_dynamic_context(msg) -> bool:
    """这条消息是不是「本轮易变上下文」消息。"""
    return DYNAMIC_CONTEXT_HEADER in _msg_content(msg)


def inject_dynamic_context(messages: list, context: str | None = None,
                           state=None, query: str = "") -> list:
    """在最后一条 user 消息**前面**插一条「本轮易变上下文」user 消息。

    - messages 支持 [{role, content}, ...] 和 ChatMessage 两种形状。
    - 幂等：最后一条 user 消息前面已经是动态上下文 → 什么都不做。
    - 返回**新** list（不原地改调用方的 list）。
    """
    msgs = list(messages or [])
    if not msgs:
        return msgs
    idx = None
    for i in range(len(msgs) - 1, -1, -1):
        if _msg_role(msgs[i]) == "user":
            idx = i
            break
    if idx is None:
        return msgs
    if idx > 0 and is_dynamic_context(msgs[idx - 1]):
        return msgs
    ctx = (context if context is not None
            else build_dynamic_context(state=state, query=query))
    if not ctx:
        return msgs
    like = msgs[idx]
    if isinstance(like, dict):
        new_msg = {"role": "user", "content": ctx}
    else:
        try:
            new_msg = type(like)(role="user", content=ctx)
        except Exception:  # noqa: BLE001
            new_msg = {"role": "user", "content": ctx}
    msgs.insert(idx, new_msg)
    return msgs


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


from app.agents.llm.value_normalization import usage_int as _usage_int


def _usage_first(raw: dict, keys: tuple[str, ...]) -> int:
    """按顺序取第一个能转成 int 的字段值（取不到就 0）。"""
    for key in keys:
        if key in raw:
            value = _usage_int(raw.get(key))
            if value:
                return value
    return 0


def _usage_cache_hit(raw: dict) -> tuple[int, str]:
    """取缓存命中（cache read）数 + 它的语义。

    返回 (tokens, semantics)，semantics ∈ {"subset", "exclusive", "none"}。
    """
    details = raw.get("prompt_tokens_details")
    if isinstance(details, dict):
        value = _usage_int(details.get("cached_tokens"))
        if value:
            return value, "subset"
    value = _usage_int(raw.get("prompt_cache_hit_tokens"))
    if value:
        return value, "subset"
    for key in ("cache_hit_tokens", "cached_tokens"):
        value = _usage_int(raw.get(key))
        if value:
            return value, "subset"
    value = _usage_int(raw.get("cache_read_input_tokens"))
    if value:
        return value, "exclusive"
    for key in ("cache_read_tokens", "cache_read_input_token_count"):
        value = _usage_int(raw.get(key))
        if value:
            return value, "exclusive"
    details = raw.get("input_token_details")
    if isinstance(details, dict):
        # LangChain 的 usage_metadata: input_tokens 就是 OpenAI 的 prompt_tokens
        # （**含**缓存命中那部分）-> subset 语义。
        # 这样同一次请求无论走轻量路径还是标准路径，算出来的桶完全一样。
        for key in ("cache_read", "cache_read_tokens"):
            value = _usage_int(details.get(key))
            if value:
                return value, "subset"
    value = _usage_int(raw.get("cached_content_token_count"))
    if value:
        return value, "subset"
    return 0, "none"


def _usage_cache_write(raw: dict) -> int:
    """取缓存写入（cache creation）数。"""
    value = _usage_int(raw.get("cache_creation_input_tokens"))
    if value:
        return value
    for key in ("cache_write_tokens", "cache_creation_tokens",
                "prompt_cache_write_tokens"):
        value = _usage_int(raw.get(key))
        if value:
            return value
    details = raw.get("input_token_details")
    if isinstance(details, dict):
        value = _usage_int(details.get("cache_creation"))
        if value:
            return value
    details = raw.get("prompt_tokens_details")
    if isinstance(details, dict):
        value = _usage_int(details.get("cache_creation_tokens"))
        if value:
            return value
    return 0


def _usage_cache_miss(raw: dict) -> int:
    """取缓存未命中数（provider 明确报了才算，0 = 没报）。"""
    value = _usage_int(raw.get("prompt_cache_miss_tokens"))
    if value:
        return value
    value = _usage_int(raw.get("cache_miss_tokens"))
    if value:
        return value
    details = raw.get("input_token_details")
    if isinstance(details, dict):
        value = _usage_int(details.get("cache_miss"))
        if value:
            return value
    return 0


#: 认得出来的 usage 字段（用来判断 provider 到底返没返 usage）
_KNOWN_USAGE_KEYS = (
    "prompt_tokens", "input_tokens", "prompt_token_count",
    "completion_tokens", "output_tokens", "candidates_token_count",
    "total_tokens", "total_token_count",
    "prompt_tokens_details", "input_token_details",
    "prompt_cache_hit_tokens", "prompt_cache_miss_tokens",
    "cache_hit_tokens", "cached_tokens", "cache_read_input_tokens",
    "cache_read_tokens", "cache_write_tokens", "cache_creation_input_tokens",
    "cache_creation_tokens", "cache_miss_tokens", "cached_content_token_count",
)


def normalize_usage(raw) -> dict:
    """把 provider 的 usage 载荷归一化成统一的「桶」字典。

    返回：
        {"prompt_tokens": int, "completion_tokens": int, "total_tokens": int,
         "cache_hit_tokens": int, "cache_miss_tokens": int,
         "cache_write_tokens": int, "got_real": bool, "cache_hit_rate": float}

    认不出来的形状 -> 全 0、got_real=False、cache_hit_rate=0.0（绝不抛）。
    """
    empty = {
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
        "cache_hit_tokens": 0,
        "cache_miss_tokens": 0,
        "cache_write_tokens": 0,
        "got_real": False,
        "cache_hit_rate": 0.0,
    }
    try:
        if not isinstance(raw, dict) or not raw:
            return empty
        prompt = _usage_first(raw, ("prompt_tokens", "input_tokens",
                                    "prompt_token_count"))
        completion = _usage_first(raw, ("completion_tokens", "output_tokens",
                                        "candidates_token_count"))
        total = _usage_first(raw, ("total_tokens", "total_token_count"))
        hit, semantics = _usage_cache_hit(raw)
        write = _usage_cache_write(raw)
        miss = _usage_cache_miss(raw)
        if not miss:
            if semantics == "subset":
                # 命中是 prompt 的子集 -> 没命中的就是剩下的
                miss = max(0, prompt - hit) if prompt else 0
            elif semantics == "exclusive":
                # prompt 不含命中部分；写缓存的也算「没命中」（写缓存要现算）
                miss = prompt + write if prompt else 0
        if not total and (prompt or completion):
            total = prompt + completion
        known = any(key in raw for key in _KNOWN_USAGE_KEYS)
        out = dict(empty)
        out.update(
            prompt_tokens=prompt,
            completion_tokens=completion,
            total_tokens=total,
            cache_hit_tokens=hit,
            cache_miss_tokens=miss,
            cache_write_tokens=write,
            got_real=known,
        )
        denom = hit + miss
        out["cache_hit_rate"] = round(hit / denom, 4) if denom > 0 else 0.0
        return out
    except Exception:  # noqa: BLE001
        return empty


class UsageEvent(str):
    """usage 事件（str 子类，文本为空）。

    为什么是 str 子类而不是 tuple：
    chat_stream 的老消费方（chat_window/worker._StreamWorker）只认 str ——
    它把每个 yield 直接丢进 Signal(str)，PyQt5 收到 tuple 会直接抛
    TypeError（实测：emit(): argument 1 has unexpected type 'tuple'），
    整轮聊天会变成一个失败气泡。

    做成「空文本的 str 子类」之后：
      - 老消费方：当成空字符串 -> UI 一个字都不变；
      - 新消费方：ev.payload / ev[1] 拿到完整 usage 字典，
        ev[0] 是 "meta"，tuple(ev) == ("meta", payload)，
        跟 LangChain 那条路径的事件形状完全一致。
    """

    __slots__ = ("payload",)

    def __new__(cls, payload: dict):
        obj = super().__new__(cls, "")
        obj.payload = dict(payload or {})
        return obj

    @property
    def event(self) -> str:
        return str(self.payload.get("event") or "usage")

    def __getitem__(self, key):
        # str 的下标访问被换成「元组式」访问：ev[0] -> "meta"，ev[1] -> payload
        if isinstance(key, str):
            return self.payload[key]
        return ("meta", self.payload)[key]

    def __iter__(self):
        return iter(("meta", self.payload))


def build_usage_event(usage: dict) -> UsageEvent:
    """把归一化后的 usage 打包成事件（两条后端路径形状一致）。"""
    payload = {"event": "usage"}
    try:
        payload.update(usage or {})
    except Exception:  # noqa: BLE001
        pass
    return UsageEvent(payload)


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
_INTENT_TOOL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    # 提醒类（多种常见说法）—— 放在最前，避免被 open_app 的「开」误匹配
    ("add_reminder", re.compile(
        r"(?:(?:帮?我)?(?:设置|设个|设一下|加个|定个|定)?(?:提醒|闹钟)|"
        r"提醒我|叫我|到点叫我|"
        r"\d+\s*(?:分钟|秒钟|秒|小时|天|个钟头?)\s*(?:之后?|后)\s*提醒|"
        r"(?:之后?|后)\s*(?:提醒|叫我|告诉我))"
        r"[^.。!！?？\n]*",
        re.UNICODE)),
    # 备用：纯「XX 分钟后」类
    ("add_reminder", re.compile(
        r"\d+\s*(?:分钟|秒钟|秒|小时|天|个钟头?)\s*(?:之后?|后)\s*"
        r"(?:提醒|叫我|告诉我)",
        re.UNICODE)),
    # 「10 秒后叫我」「5 分钟后告诉我要」
    ("add_reminder", re.compile(
        r"\d+\s*(?:分钟|秒钟|秒|小时|天|个钟头?)"
        r"\s*(?:之后?|后)\s*(?:叫我|告诉我|喊我)",
        re.UNICODE)),
    # 记住类（也在 open_app 前，避免「记住 QQ」之类被误判）
    ("remember_fact", re.compile(
        r"(?:请|帮我)?(?:记住|记一下|别忘了|记着|记下)"
        r"(?:[：:，,。\s]*)"
        r"([\u4e00-\u9fffA-Za-z0-9].{1,80})",
        re.UNICODE)),
    # 中文动作：打开 / 启动 / 拉起 / 调出 / 运行 / 打开 XX 吧
    # 「开」单独使用时必须后接空白 / 引号 / 数字 / 字母，避免「开会」误匹配
    ("open_app", re.compile(
        r"(?:帮我|请)?(?:打开|启动|拉起|调出|运行|调用|跑)"
        r"\s*[\"「『]?([^\s\"」』。,，.!！?？]{1,30})",
        re.UNICODE)),
    # 单独的「开」+ 空格 / 引号 / 数字 等明确动作语境
    ("open_app", re.compile(
        r"(?:帮我|请)?开\s+[\"「『]?([^\s\"」』。,，.!！?？]{1,30})",
        re.UNICODE)),
    # 查询类（计算/时间/状态/单位换算/农历/截图/系统信息）
    # 「今天」必须后接 (几号|周几|星期几|几)，避免「今天心情不错」误匹配
    ("query", re.compile(
        r"(?:(?:现在)?几[点号]了?|今天(?:几号|周几|星期几)|现在时间|"
        r"你(?:怎么?样|状态如何|心情如何|饿不饿))",
        re.UNICODE)),
    # 备用：屏幕/系统类查询
    ("query", re.compile(
        r"(?:(?:电脑|机器|系统|内存|CPU|处理器)\s*(?:配置|信息|占用|多少|咋样|如何)?|"
        r"看下?(?:下)?(?:桌面|屏幕)|截(?:一张|个)?图|"
        r"查(?:一下)?\s*(?:cpu|内存|CPU|占用|天气|温度)|"
        r"(?:帮我)?(?:查|看看|了解)(?:一下)?\s*(?:系统|电脑|机器|配置|状态))",
        re.UNICODE)),
    # 天气查询意图，容忍「查…天气」中间夹城市名
    ("get_weather", re.compile(
        r"(?:天气|气温|温度|降雨|降水概率|冷不冷|热不热|要不要带伞|该带伞)"
        r"|查(?:一下|一查|查)?\s*[^，。！？\n]{0,8}?(?:天气|气温|温度)"
        r"|[^，。！？\n]{0,8}?天气(?:怎么样|如何|如何呀|咋样|好吗)",
        re.UNICODE)),
    # ActivityWatch 活动查询意图：触发 force_tool_use 让国产模型乖乖发出 tool_calls
    # 触发关键词：刚才/最近/过去/在干嘛/在做什么/看了什么/用过什么/
    #             当前窗口/焦点窗口/打开什么/哪些网站
    ("aw_query", re.compile(
        r"(?:"
        # 「我刚才在干嘛/做什么/看了什么/用了什么」
        #    / 「过去一小时看了什么」(中文时间词 + 动词)
        r"(?:我|主人)?(?:刚才|刚刚|之前|最近|过去)"
        r"(?:(?:一?[半个]?|(?:[两三四五六七八九零一1-9]|\d+)\s*)?\s*(?:分钟|秒钟|秒|min|小时|h|个?钟头))?"
        r"(?:在|都|)?"
        r"(?:干(?:嘛|什么|了些啥|了啥)|做(?:什么了|些啥|了啥)|看了?什么|用了?什么|看过?什么|浏览过?什么)"
        r"|"
        # 「我现在用哪个窗口/当前打开什么应用」
        r"(?:我|主人)?(?:当前|此刻|现在|正?在)"
        r"(?:用|开|看|浏览|焦点)?(?:哪个|什么|哪儿|啥)"
        r"(?:窗口|应用|程序|网站|标签|页面|网页)"
        r"|"
        # 「最近看了哪些网站」
        r"(?:我|主人)?(?:最近|刚才|刚刚|过去)"
        r"(?:逛了?|看了?|打开了?|上过?|用过?)?\s*(?:哪些|什么|哪)(?:网站|网页|标签|应用)"
        r"|"
        # 「aw 状态 / 工具在不在」
        r"aw\s*(?:状态|工具|在不在|有没有)"
        r"|"
        # 「ActivityWatch / 活动感知 在吗」
        r"(?:activity\s*watch|活动感知)\s*(?:在吗|开了吗|状态|怎么用)"
        r")",
        re.UNICODE | re.IGNORECASE)),
    # 搜索类（实时信息/时效性内容/未知答案）—— web_search 工具
    # 触发 force_tool_use 的关键词：
    # - 时效性词（最新一集/最近一期等）
    # - 求知欲（搜一下/搜索/查查 + XX 是什么）
    # - 内容查询（讲了什么/说了什么/演了什么）
    # - 事实核查（XX 是不是 / XX 真的吗）
    ("web_search", re.compile(
        r"(?:最新[一]?(?:集|期|话|话集|章节|章|话剧情|消息|动态|进展|进展如何)|"
        r"最近[一]?(?:集|期|话|章|更新|发布)|"
        r"(?:(?:帮?我)?(?:搜|搜索|查查|查一下|查一查|找下?|找一下|搜一下|搜一搜|搜搜))"
        r"[^.。!！?？\n]{0,40}|"
        r"(?:讲(?:了|的)?什么|演(?:了|的)?什么|说(?:了|的)?什么|内容|剧情|进展|消息|"
        r"新(?:闻|动态)|官方(?:说|发[布布]?))"
        r"[^.。!！?？\n]{0,40}|"
        r"(?:现在|当前|今年|最近)\s*(?:.{1,20}?)\s*(?:怎么样|如何|怎样|什么|几号|多少))",
        re.UNICODE)),
)


def detect_action_intent(text: str) -> Optional[str]:
    """轻量判定用户消息是否需要工具调用。

    返回：
        - None：自由文本（闲聊/情绪/否定），不强制调工具
        - str：命中的工具类别（"open_app"/"add_reminder"/"remember_fact"/
              "query"/"get_weather"/"web_search"），
              代表「这一轮必须调工具，否则就是幻觉」
    """
    if not text:
        return None
    text = text.strip()
    for intent, pat in _INTENT_TOOL_PATTERNS:
        m = pat.search(text)
        if not m:
            continue
        # 否定要认：触发词前面带否定词的一律不算（主人说「别做」桌宠不能做完还报喜）
        if _NEGATION_RE.search(text[max(0, m.start() - 8):m.start()]):
            log.debug("detect_action_intent: %s 命中但前面有否定，跳过", intent)
            continue
        return intent
    return None


# 否定词：出现在动作词之前的一个小窗口里就算数
# 紧邻匹配会漏掉「不用设提醒」（触发词在「提醒」上，前面是「不用设」）
# 放在动作词后面的不算否定——「提醒我别忘了带伞」是提醒的内容，仍要设提醒
_NEGATION_RE = re.compile(r"(?:不要|别|不用|不需要|无需|没必要|禁止|甭|勿|取消)")


def request_action_parts(text: str) -> list[str]:
    """Return the explicit action clauses used by completion tracking."""
    parts = re.split(r"[，,；;]|\s*(?:然后|接着|再帮|并且|并|同时|顺便|另外|以及|还有)\s*",
                     (text or "").strip())
    return [p.strip() for p in parts if p.strip() and _ACTION_VERB_RE.search(p)]


def count_request_actions(text: str) -> int:
    """数出主人这句话里并列了几件要做的事（0 / 1 / 2 / 3+）。

    用纯语言分句计数，不碰工具注册表（意图名不等于实际工具名，按名字比会误判）。
    调用方拿它跟「实际执行了几个不同工具」比大小，判断是不是只做了一半。

        「查一下广州天气，提醒我明天带伞」   → 2
        「帮我搜一下十月新番，并打开B站」     → 2
        「打开QQ」                            → 1
        「今天天气怎么样」                    → 0（没有动作动词）
    """
    return len(request_action_parts(text))


# 「要做一件事」的动词信号（保守，宁可少算也不要多数）
_ACTION_VERB_RE = re.compile(
    r"(?:查|搜|搜一|寻找|找一|打开|启动|运行|拉起|设置|设个|设一下|定个|定一个|加个|添加|"
    r"记住|记一下|记下|提醒|叫我|到点|翻译|算一下|计算|下载|发送|发一下|安排|"
    r"看看|看一下|看一下|列出|帮我查|帮我想|生成|写一个|新建|删除|关闭|锁屏)"
)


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
