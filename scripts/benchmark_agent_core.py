"""Offline benchmarks: no real model, tools, memory service or user databases.

Run: E:/python3.10.10/python.exe scripts/benchmark_agent_core.py --output PATH
UI: real chunk/bubble methods and QLabel; chat rendering/TTS/signals are stubs.
Checkpoint: real one-node LangGraph/SQLite; timings exclude model/network latency.
"""
import argparse
import asyncio
import cProfile
import hashlib
import json
import logging
import os
from pathlib import Path
import platform
import pstats
import sqlite3
import statistics
import sys
import tempfile
import time
from types import SimpleNamespace as NS
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from app.core.dependencies import enable_legacy_packages
from app.core.platform.msvc_runtime import preload_system_msvc_runtime

enable_legacy_packages(Path(__file__).resolve().parents[1])
preload_system_msvc_runtime()
from app.agents.runtime.agent import AgentLoop
from app.agents.runtime.langchain_agent import LangChainAgent, convert_tools
from app.agents.llm.llm_client import (LLMClient)
from app.core.configuration.config import (LLMConfig)
from app.agents.prompting.prompt_layer import (inject_dynamic_context)
from app.agents.tools import Tool, ToolRegistry
from jsonschema import Draft7Validator


def measure(fn, n=100):
    fn()
    samples = []
    for _ in range(5):
        start = time.perf_counter()
        for _ in range(n):
            fn()
        samples.append((time.perf_counter() - start) * 1000 / n)
    return round(statistics.median(samples), 4)


def registry():
    reg = ToolRegistry()
    reg.register(Tool("calculate", "Synthetic tool", {
        "type": "object", "properties": {"expression": {"type": "string"}},
        "required": ["expression"], "additionalProperties": False,
    }, lambda expression: "结果为三"))
    reg.register(Tool("open_app", "Synthetic application tool; does not open anything", {
        "type": "object", "properties": {"app_name": {"type": "string"}},
        "required": ["app_name"],
    }, lambda app_name: "合成操作成功"))
    return reg


def validation():
    reg = registry()
    tool = reg.get("calculate")
    args = {"expression": "1+2"}
    validator = Draft7Validator(tool.parameters)
    encoded = json.dumps(args)
    return {name: measure(fn, 3000) for name, fn in {
        "json_parse_ms": lambda: json.loads(encoded),
        "new_validator_validate_ms": lambda: list(Draft7Validator(tool.parameters).iter_errors(args)),
        "cached_validator_validate_ms": lambda: list(validator.iter_errors(args)),
        "execute_ms": lambda: reg.execute("calculate", encoded),
        "tool_body_ms": lambda: tool.fn(**args),
    }.items()}


def streaming():
    from app.core.qt.qt_compat import QApplication, QLabel
    from app.ui.chat_window import ChatWindow
    from app.ui.pet_window import PetWindow
    qt_app = QApplication.instance() or QApplication(["benchmark"])
    label = QLabel()
    label.show()
    qt_app.processEvents()
    rows = []
    for length in (512, 2048, 8192, 16384):
        text = ("这是一段用于测量流式更新的中文说明，包含空格 和标点。" * 700)[:length]
        for chunk in (2, 8, 32):
            for skip_duplicate in (False, True):
                counters = {}

                def once():
                    counters.clear()
                    counters.update(signals=0, duplicates=0, layouts=0, refreshes=0)
                    pet = NS(_bubble_ws_src="", _bubble_ws_out="", _bubble_text="",
                             _bubble_label=label, _bubble_timer=NS(start=lambda: None))

                    def place():
                        counters["layouts"] += 1
                        label.adjustSize()

                    def emit(value):
                        counters["signals"] += 1
                        if value == pet._bubble_ws_src:
                            counters["duplicates"] += 1
                            if skip_duplicate:
                                return
                        PetWindow.show_streaming_bubble(pet, value)

                    def refresh():
                        counters["refreshes"] += 1

                    pet._place_bubble = place
                    window = NS(_current_bot_msg=NS(content=""), _streaming_raw="",
                                _san_len=0, _SAN_STEP=32, _streaming_san="",
                                _reply_pacing_on=False, trace=None,
                                _note_turn_progress=lambda: None,
                                _reply_source_texts=lambda: (), _streaming_shows_live=lambda: True,
                                _refresh_streaming_message=refresh,
                                streaming_chunk=NS(emit=emit), _tts_drain_sentences=lambda t: None)
                    for i in range(0, len(text), chunk):
                        ChatWindow._on_chunk(window, text[i:i + chunk])

                elapsed = measure(once, 1)
                rows.append(dict(chars=length, chunk_chars=chunk, skip_duplicate=skip_duplicate,
                                 elapsed_ms=elapsed, **counters))
    label.close()
    return rows


def history(chars):
    count = max(2, min(50, chars // 240))
    return [{"role": "user" if i % 2 == 0 else "assistant",
             "content": "合成历史" * (chars // count // 4)} for i in range(count)]


def call(index, expression="应用甲"):
    return dict(id=f"call_{index}", name="open_app",
                arguments=json.dumps({"app_name": expression}))


class ScriptClient:
    cfg = NS(max_tokens=1000)
    system_prompt = "基准助手"

    def __init__(self, rounds):
        self.rounds, self.calls = rounds, []

    async def chat_stream_events(self, messages, tools=None, cancel_check=None,
                                 force_tool_use=False, max_tokens=None):
        index = len(self.calls)
        self.calls.append(dict(messages=len(messages), forced=force_tool_use, tools=len(tools or []),
                               input_sha256=hashlib.sha256(json.dumps(
                                   messages, sort_keys=True, ensure_ascii=False).encode()).hexdigest(),
                               content_chars=sum(len(m.get("content") or "") for m in messages)))
        reply = self.rounds[min(index, len(self.rounds) - 1)]
        if isinstance(reply, list):
            yield "finish", {"tool_calls": reply, "content": ""}
        else:
            yield "text", reply
            yield "finish", {"tool_calls": [], "content": reply}


async def react():
    rows = []
    scenarios = {
        "chat": ("你好呀", ["你好呀，今天过得怎么样？"]),
        "one_tool": ("打开应用甲", [[call(1)], "合成操作完成。"]),
        "two_same_tool_tasks": ("打开应用甲，并打开应用乙",
                                [[call(1), call(2, "应用乙")], "两项合成操作均已完成。"]),
        "tool_refused": ("打开应用甲", ["主人可以自己试试看。"]),
    }
    for chars in (0, 2400, 12000):
        for name, (query, rounds) in scenarios.items():
            samples = []
            for _ in range(7):
                client = ScriptClient(rounds)
                agent = AgentLoop(client, registry())
                messages = history(chars) if chars else []
                messages.append(dict(role="user", content=query))
                start = time.perf_counter()
                events = [ev async for ev in agent.run(messages)]
                samples.append((time.perf_counter() - start) * 1000)
            if name != "chat":
                assert client.calls[0]["forced"], "Scenario must trigger the action-intent path"
                assert client.calls[0]["tools"], "Synthetic tools must be visible"
            if name == "two_same_tool_tasks":
                assert len(client.calls) == 2
                assert not any(ev[0] == "meta" and ev[1].get("event") == "partial_retry"
                               for ev in events)
            rows.append(dict(scenario=name, history_chars=chars,
                             elapsed_ms=round(statistics.median(samples), 4),
                             llm_calls=len(client.calls), requests=client.calls,
                             tools_executed=sum(ev[0] == "tool" for ev in events),
                             corrections=[ev[1].get("event") for ev in events if ev[0] == "meta"]))
    return rows


async def retries():
    import app.agents.llm.llm_client as lc
    rows = []
    for ignored in (False, True):
        client = LLMClient.__new__(LLMClient)
        client.cfg = LLMConfig(api_key="offline-benchmark-value", model="offline-bench-model")
        client.system_prompt, client._force_attempts = "基准助手", 0
        requests = []

        async def request(url, payload, headers, cancel_check=None):
            requests.append(dict(messages=len(payload["messages"]),
                                 tool_choice=payload.get("tool_choice"),
                                 chars=sum(len(m.get("content") or "") for m in payload["messages"])))
            yield "text", "主人可以自己算算看。"
            yield "finish", {"tool_calls": [], "content": "主人可以自己算算看。"}

        client._do_stream_request = request
        capability = {"ignored": ignored}

        def note_ignored(model):
            capability["ignored"] = True

        with patch.object(lc, "_tool_choice_is_ignored",
                          side_effect=lambda model: capability["ignored"]), patch.object(
                lc, "_note_tool_choice_ignored", side_effect=note_ignored):
            events = [ev async for ev in AgentLoop(client, registry()).run(
                [dict(role="user", content="打开应用甲")])]
        rows.append(dict(known_ignored=ignored, http_attempts=len(requests), requests=requests,
                         corrections=[ev[1].get("event") for ev in events if ev[0] == "meta"]))
        assert len(requests) == 2
    return rows


async def checkpoints(tmp):
    from langchain_core.messages import AIMessage, HumanMessage
    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
    from langgraph.graph import END, START, MessagesState, StateGraph
    rows = []
    for chars in (480, 2400, 12000):
        path = tmp / f"checkpoint-{chars}.sqlite"
        conversion_ms = measure(lambda: LangChainAgent._checkpoint_input(
            LangChainAgent._to_lc_history(history(chars))))

        async def node(state):
            return {"messages": [AIMessage(content="离线测试回复")]}

        async with AsyncSqliteSaver.from_conn_string(str(path)) as saver:
            builder = StateGraph(MessagesState)
            builder.add_node("offline_model", node)
            builder.add_edge(START, "offline_model")
            builder.add_edge("offline_model", END)
            graph = builder.compile(checkpointer=saver)
            memory_graph = builder.compile()
            config = {"configurable": {"thread_id": "bench"}}
            samples, growth = [], []
            for index in range(30):
                payload = LangChainAgent._checkpoint_input(
                    LangChainAgent._to_lc_history(history(chars)) +
                    [HumanMessage(content=f"合成问题{index}")])
                start = time.perf_counter()
                state = await graph.ainvoke({"messages": payload}, config)
                samples.append((time.perf_counter() - start) * 1000)
                from app.agents.runtime.checkpoint_maintenance import retain_checkpoints
                await retain_checkpoints(saver, "bench")
                assert len(state["messages"]) == len(history(chars)) + 2
                if index in (9, 19, 29):
                    with sqlite3.connect(path) as conn:
                        row_count, blob_bytes = conn.execute(
                            "SELECT COUNT(*), SUM(LENGTH(checkpoint)) FROM checkpoints").fetchone()
                    growth.append(dict(turns=index + 1, rows=row_count, blob_bytes=blob_bytes))
            no_saver_samples = []
            for _ in range(10):
                payload = LangChainAgent._checkpoint_input(
                    LangChainAgent._to_lc_history(history(chars)))
                start = time.perf_counter()
                await memory_graph.ainvoke({"messages": payload})
                no_saver_samples.append((time.perf_counter() - start) * 1000)
            latest = await saver.aget_tuple(config)
            with sqlite3.connect(path) as conn:
                before_count, before_bytes = conn.execute(
                    "SELECT COUNT(*), SUM(LENGTH(checkpoint)) FROM checkpoints").fetchone()
            await LangChainAgent._prune_bloated_checkpoint(
                NS(_checkpointer=saver, thread_id="bench"), max_bytes=1)
            cleared = await saver.aget_tuple(config) is None
            with sqlite3.connect(path) as conn:
                count, total, largest = conn.execute(
                    "SELECT COUNT(*), SUM(LENGTH(checkpoint)), MAX(LENGTH(checkpoint)) "
                    "FROM checkpoints").fetchone()
            rows.append(dict(history_chars=chars, conversion_ms=conversion_ms,
                             retained_rows=before_count, retained_blob_bytes=before_bytes,
                             graph_turn_ms=round(statistics.median(samples[1:]), 4), turns=30,
                             rows=count, blob_bytes=total, largest_blob_bytes=largest,
                             main_and_wal_bytes=sum(p.stat().st_size for p in (
                                 path, Path(str(path) + "-wal")) if p.exists()),
                             checkpoint_type=type(latest.checkpoint).__name__,
                             prune_at_one_byte_cleared=cleared,
                             graph_without_saver_ms=round(statistics.median(no_saver_samples[1:]), 4),
                             growth=growth,
                             latest_messages=len(state["messages"])))
    return rows


def parity():
    called = []
    reg = ToolRegistry()
    reg.register(Tool("bench_bounded", "Synthetic tool", {
        "type": "object", "properties": {"value": {"type": "integer", "minimum": 0}},
        "required": ["value"],
    }, lambda value: called.append(value) or "合成结果"))
    result = reg.execute("bench_bounded", {"value": -1})
    before = len(called)
    standard = convert_tools(reg)[0].invoke({"value": -1})
    return dict(react_status=result.status, react_error_code=result.error_code,
                standard_executed=len(called) > before, standard_result=str(standard))


async def barrier():
    reg = registry()
    reg.get("open_app").fn = lambda app_name: time.sleep(float(app_name)) or "合成结果"
    client = ScriptClient([[call(1, "0.1"), call(2, "0.001")], "两项计算完成。"])
    times, progress = [], []
    start = time.perf_counter()
    async for ev in AgentLoop(client, reg).run([dict(role="user", content="打开应用甲")]):
        if ev[0] == "tool":
            times.append(round((time.perf_counter() - start) * 1000, 3))
        elif ev[0] == "meta" and ev[1].get("event") == "tool_completed":
            progress.append(dict(index=ev[1]["index"],
                                 ms=round((time.perf_counter() - start) * 1000, 3)))
    return dict(tool_delays_ms=[100, 1], result_event_times_ms=times, completion_progress=progress)


async def first_text_latency():
    class SlowClient(ScriptClient):
        async def chat_stream_events(self, messages, **kwargs):
            for _ in range(8):
                await asyncio.sleep(0.01)
                yield "text", "你好呀！"
            yield "finish", {"tool_calls": [], "content": ""}

    direct_start = time.perf_counter()
    direct_first = None
    async for ev, data in SlowClient([]).chat_stream_events([]):
        if ev == "text" and direct_first is None:
            direct_first = (time.perf_counter() - direct_start) * 1000
    start = time.perf_counter()
    first = None
    async for ev in AgentLoop(SlowClient([]), registry()).run([dict(role="user", content="你好")]):
        if ev[0] == "text" and first is None:
            first = (time.perf_counter() - start) * 1000
    return dict(synthetic_chunks=8, chunk_delay_ms=10, first_text_ms=round(first, 3),
                direct_client_first_text_ms=round(direct_first, 3),
                total_ms=round((time.perf_counter() - start) * 1000, 3))


def sanitizer_profile():
    from app.agents.llm.response import (sanitize_text)
    text = ("这是一段用于测量流式更新的中文说明，包含空格 和标点。" * 700)[:8192]
    profile = cProfile.Profile()
    profile.enable()
    for end in range(8, len(text) + 1, 32):
        sanitize_text(text[:end])
    profile.disable()
    stats = pstats.Stats(profile)
    entries = sorted(stats.stats.items(), key=lambda item: item[1][3], reverse=True)[:12]
    return [dict(file=Path(key[0]).name, line=key[1], function=key[2],
                 calls=value[1], self_ms=round(value[2] * 1000, 3),
                 cumulative_ms=round(value[3] * 1000, 3)) for key, value in entries]


def dynamic_context():
    from app.agents.prompting.prompt_layer import DYNAMIC_CONTEXT_HEADER
    with patch("app.agents.llm.llm_client.build_dynamic_context",
               return_value=DYNAMIC_CONTEXT_HEADER + "合成内容") as build:
        first = inject_dynamic_context([dict(role="user", content="合成问题")])
        assert inject_dynamic_context(first) == first
        return dict(injections=2, context_build_calls=build.call_count)


async def async_sections(tmp):
    return dict(react=await react(), layered_retry=await retries(),
                checkpoints=await checkpoints(tmp), tool_barrier=await barrier(),
                first_text_latency=await first_text_latency())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--reuse-streaming", type=Path,
                        help="Reuse expensive UI/validator samples from a previous JSON run")
    options = parser.parse_args()
    logging.basicConfig(level=logging.ERROR)
    with tempfile.TemporaryDirectory(prefix="desktop-pet-agent-bench-") as directory:
        tmp = Path(directory)
        os.environ["DESKTOP_PET_TOKEN_LEDGER"] = str(tmp / "usage.jsonl")
        with patch("app.agents.prompting.prompt_layer.get_memory_block", return_value=""), patch(
                "app.agents.llm.llm_client._TOOL_CHOICE_CACHE", tmp / "denylist.json"), patch(
                "app.agents.tools._unlock.compute_unlocked",
                return_value={"calculate", "open_app", "bench_bounded"}):
            result = (json.loads(options.reuse_streaming.read_text(encoding="utf-8"))
                      if options.reuse_streaming else dict(
                          environment=dict(python=platform.python_version(),
                                           platform=platform.platform(), method="offline warm median"),
                          validators=validation(), streaming=streaming()))
            result.update(schema_parity=parity(), dynamic_context=dynamic_context())
            result["sanitizer_profile"] = sanitizer_profile()
            result.update(asyncio.run(async_sections(tmp)))
    output = json.dumps(result, ensure_ascii=False, indent=2)
    if options.output:
        options.output.write_text(output + "\n", encoding="utf-8")
    print(output)


if __name__ == "__main__":
    main()
