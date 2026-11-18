"""Agent 评估（Evaluator）。"""
from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

log = logging.getLogger(__name__)


#  Mock LLM 客户端（按脚本回放）


@dataclass
class MockScript:
    """一组预设的 LLM 回复（按调用顺序消费）。"""
    responses: list[str]
    system_prompts_seen: list[str] = field(default_factory=list)


from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult


class MockChatModel(BaseChatModel):
    """离线脚本模型；实际编排仍由生产 LangChain 图执行。"""
    script: MockScript
    call_count: int = 0

    @property
    def _llm_type(self):
        return "offline-script"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        self.call_count += 1
        self.script.system_prompts_seen.extend(str(m.content) for m in messages if m.type == "system")
        raw = self.script.responses.pop(0) if self.script.responses else ""
        calls = [{"name": c["name"], "args": json.loads(c["arguments"]), "id": c["id"]}
                 for c in _parse_tool_markers(raw)]
        return ChatResult(generations=[ChatGeneration(message=AIMessage(
            content=_strip_tool_markers(raw), tool_calls=calls))])

    async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
        return self._generate(messages, stop, run_manager, **kwargs)


_TOOL_MARKER_RE = re.compile(
    r"<tool>([a-zA-Z_][\w]*)\|(\{.*?\})</tool>", re.DOTALL)


def _parse_tool_markers(text: str) -> list[dict]:
    out: list[dict] = []
    for i, m in enumerate(_TOOL_MARKER_RE.finditer(text)):
        out.append({
            "id": f"mock_call_{i}",
            "name": m.group(1),
            "arguments": m.group(2),
        })
    return out


def _strip_tool_markers(text: str) -> str:
    return _TOOL_MARKER_RE.sub("", text).strip()


#  EvalCase / EvalReport


@dataclass
class EvalCase:
    """单条评估用例。"""
    name: str
    user_message: str
    mock_responses: list[str]               # mock LLM 输出（按顺序）
    expected_tools: list[str] = field(default_factory=list)
    expected_tool_args: dict = field(default_factory=dict)
    # 期望：tools[name] 的 args 必须包含 expected_tool_args[name] 的所有字段
    expected_final_keywords: list[str] = field(default_factory=list)
    max_tool_calls: int = 6
    description: str = ""

    @property
    def is_async(self) -> bool:
        return False


@dataclass
class EvalResult:
    """单条用例的评估结果。"""
    case_name: str
    success: bool
    tool_calls_made: list[tuple[str, dict]] = field(default_factory=list)
    final_text: str = ""
    error: str = ""
    duration_ms: int = 0
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "case_name": self.case_name,
            "success": self.success,
            "tool_calls": [{"name": n, "args": a} for n, a in self.tool_calls_made],
            "final_text": self.final_text[:300],
            "error": self.error,
            "duration_ms": self.duration_ms,
            "notes": self.notes,
        }


#  Evaluator 主体


class Evaluator:
    """运行一组 EvalCase，输出报告。"""

    def __init__(self, agent_factory: Callable[[MockChatModel], object]):
        """
        Args:
            agent_factory: 接受 mock_client，返回一个 LangChainAgent 对象，
                           该对象必须有 `run(messages)` 异步生成器。
        """
        self.factory = agent_factory

    async def _run_case(self, case: EvalCase) -> EvalResult:
        script = MockScript(responses=list(case.mock_responses))
        client = MockChatModel(script=script)
        agent = self.factory(client)
        result = EvalResult(case_name=case.name, success=False)
        t0 = time.time()
        try:
            messages = [{"role": "user", "content": case.user_message}]
            tool_calls_seen: list[tuple[str, dict]] = []
            final_text_parts: list[str] = []
            # agent.run(messages) 应该返回 async iterator
            agen = agent.run(messages)
            if hasattr(agen, "__aiter__"):
                iterator = agen
            else:
                # 是 coroutine：await 后再拿 iterator
                iterator = await agen
            async for ev in iterator:
                kind = ev[0]
                if kind == "tool":
                    name, args_str = ev[1], ev[2]
                    try:
                        args = json.loads(args_str) if isinstance(args_str, str) else args_str
                    except Exception:
                        args = {}
                    tool_calls_seen.append((name, args))
                elif kind == "text":
                    final_text_parts.append(ev[1])
                elif kind == "done":
                    # executor/agent 可能把最终答案放在 done 事件里
                    if len(ev) > 1 and ev[1]:
                        final_text_parts = [ev[1]]
            result.tool_calls_made = tool_calls_seen
            result.final_text = "".join(final_text_parts)
            result.duration_ms = int((time.time() - t0) * 1000)

            notes: list[str] = []
            ok = True
            # 必调工具检查
            called = {n for n, _ in tool_calls_seen}
            for must in case.expected_tools:
                if must not in called:
                    ok = False
                    notes.append(f"未调用期望工具 {must}")
            # 工具参数检查
            for tool_name, expected_args in case.expected_tool_args.items():
                actual = next((a for n, a in tool_calls_seen if n == tool_name), None)
                if actual is None:
                    ok = False
                    notes.append(f"工具 {tool_name} 未调用（参数检查失败）")
                    continue
                for k, v in expected_args.items():
                    if k not in actual:
                        ok = False
                        notes.append(f"工具 {tool_name} 缺参 {k}")
                    elif str(actual[k]) != str(v):
                        notes.append(
                            f"工具 {tool_name} 参数 {k}={actual[k]}（期望 {v}）")
            # 工具调用次数上限
            if len(tool_calls_seen) > case.max_tool_calls:
                ok = False
                notes.append(
                    f"工具调用 {len(tool_calls_seen)} 超过上限 {case.max_tool_calls}")
            # final 关键字
            for kw in case.expected_final_keywords:
                if kw not in result.final_text:
                    ok = False
                    notes.append(f"最终答案缺关键字 {kw!r}")

            result.notes = notes
            result.success = ok and not result.error
        except Exception as e:  # noqa: BLE001
            log.exception("EvalCase %s 异常", case.name)
            result.error = str(e)
            result.success = False
        return result

    async def run_all(self, cases: list[EvalCase]) -> list[EvalResult]:
        results: list[EvalResult] = []
        for case in cases:
            r = await self._run_case(case)
            log.info("EvalCase %s: %s", case.name, "PASS" if r.success else "FAIL")
            results.append(r)
        return results

    def report(self, results: list[EvalResult]) -> str:
        """生成 Markdown 报告。"""
        total = len(results)
        passed = sum(1 for r in results if r.success)
        rate = passed / total if total else 0
        avg_ms = sum(r.duration_ms for r in results) / total if total else 0

        lines = [
            "# Agent 评估报告",
            "",
            f"- 用例总数: **{total}**",
            f"- 通过: **{passed}**",
            f"- 成功率: **{rate:.0%}**",
            f"- 平均耗时: **{avg_ms:.0f} ms**",
            "",
            "## 用例结果",
            "",
            "| 用例 | 状态 | 工具调用 | 耗时 | 备注 |",
            "|------|------|----------|------|------|",
        ]
        for r in results:
            status = "✅" if r.success else "❌"
            tools = ", ".join(f"{n}({json.dumps(a, ensure_ascii=False)[:40]})"
                              for n, a in r.tool_calls_made) or "—"
            notes = "; ".join(r.notes) if r.notes else ""
            lines.append(
                f"| {r.case_name} | {status} | {tools} | {r.duration_ms}ms | {notes[:80]} |"
            )
        return "\n".join(lines)


#  内置 EvalCase 集


def builtin_cases() -> list[EvalCase]:
    return [
        EvalCase("add_reminder_basic", "25 分钟后提醒我喝水",
                 ['<tool>add_reminder|{"text":"喝水","delay_minutes":25}</tool>', "好，25 分钟后提醒你喝水。"],
                 expected_tools=["add_reminder"], expected_tool_args={"add_reminder": {"text": "喝水", "delay_minutes": 25}}),
        EvalCase("remember_fact", "记住我不吃香菜",
                 ['<tool>remember_fact|{"content":"主人不吃香菜","category":"preference","importance":0.9}</tool>', "记住了。"],
                 expected_tools=["remember_fact"]),
        EvalCase("chat_no_tool", "今天有点累", ["辛苦啦，休息一下。"], max_tool_calls=0,
                 expected_final_keywords=["辛苦"]),
        EvalCase("calculate", "根号144加25等于多少",
                 ['<tool>calculate|{"expression":"sqrt(144)+25"}</tool>', "是37。"], expected_tools=["calculate"]),
    ]


#  入口：跑评估并写报告


async def run_eval_suite(agent_factory, output_path: Optional[str] = None) -> dict:
    """跑内置用例 + 返回统计。"""
    ev = Evaluator(agent_factory)
    cases = builtin_cases()
    results = await ev.run_all(cases)
    report = ev.report(results)
    if output_path:
        Path(output_path).write_text(report, encoding="utf-8")
        log.info("评估报告已写入 %s", output_path)
    return {
        "total": len(results),
        "passed": sum(1 for r in results if r.success),
        "report": report,
        "results": [r.to_dict() for r in results],
    }
