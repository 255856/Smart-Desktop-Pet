"""模型输出过滤、消息与用量归一化；不包含网络请求。"""
from __future__ import annotations
import logging
import re
from dataclasses import dataclass
from dataclasses import field
from typing import Optional
from app.agents.llm.value_normalization import usage_int as _usage_int

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class ModelReply:
    text: str
    usage: dict = field(default_factory=dict)
    finish_reason: str = ""
    tool_calls: tuple[dict, ...] = ()
    raw_text: str = ""
    emotion: str = ""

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

_ThinkBlockFilter = ThinkBlockFilter

MAX_COT_ONLY_RETRIES = 1

COT_ONLY_RETRY_HINT = (
    "（上一条回复的思考过程太长被截断了，主人什么都没看到。"
    "请直接用简体中文给出最终答复，最多 3 句，不要输出思考过程。）"
)

COT_ONLY_RETRY_MARK = "（上一条回复只有思考过程，没有可见内容）"

TRUNCATED_RETRY_HINT = (
    "（上一条回复被截断了，主人只看到半句话。"
    "请用简体中文把答案说完整，最多 3 句，不要输出思考过程。）"
)

TRUNCATED_RETRY_MARK = "（上一条回复被截断了，没有说完）"

COT_ONLY_RETRY_MAX_TOKENS = 4096

OUTPUT_BUDGET_SECTION = "output_budget"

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

_EMOTION_WORDS = (
    "happy|sad|angry|surprised|scared|confused|shy|proud|thinking|talking|love|skip"
)

_EMOTION_TAG_ANY_RE = re.compile(
    r"\s*\[(?:" + _EMOTION_WORDS + r")\]\s*", re.IGNORECASE)

_EMOTION_TAG_OPEN_RE = re.compile(
    r"\s*\[(?:" + _EMOTION_WORDS + r")\s*$", re.IGNORECASE)

_THINK_CLOSE_TAG_RE = re.compile(r"</think\s*>", re.IGNORECASE)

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

_LINE_INDEX_RE = r"^\s*(?:\d{1,2}\s*[.、)）]|[（(]\d{1,2}[)）]|第\s*\d{1,2}\s*[点项步])"

_SCHEMA_ECHO_LINE_RE = re.compile(
    _LINE_INDEX_RE + r"\s*[A-Za-z_][A-Za-z0-9_]{1,30}\s*[（(]\s*(?:成功|失败|已取消)\s*[)）]",
    re.UNICODE)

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

_MAX_REASONING_ANSWER_CHARS = 300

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
