# -*- coding: utf-8 -*-
"""真实链路驱动器（功能测试用）：offscreen Qt + 生产 ChatWindow + 真实 LLM / MCP / 记忆。

为什么这么接
------------
ChatWindow 是「聊天窗那条链路」的唯一入口：ui_controller 造它、它造
LangChainAgent（app/ui/chat_window/__init__.py:3300）、它跑工具、它写 token 台账。
本驱动**不改生产代码**，只是把 ChatWindow 造出来，用生产 cfg 喂它：

* registry：build_default_tools(...) + BrainController._setup_mcp()（原样调用
  生产方法，MCP server 桥接走的是产品代码）
* prompt 记忆通道：prompt_layer.register_memory_block_provider（BrainController
  启动时注册的那个 provider）
* memory_store / session_store / skills_dir / cwd / chat_cfg / level_provider
  全部照 ui_controller._show_chat_window 的实参传

偏离点（报告里必须写明）：
不造 BrainController 本体 —— 它的 __init__ 会 win_alarm.cleanup_stale()
   （会把主人在用的系统闹钟任务 disarm 掉，绝对不能在自己的测试进程里跑）。
   所以那几行接线在这里逐行复刻，registry / MCP / 记忆 provider 走的仍是生产函数。
tts=None：不真的往音箱放（主人正在用机器），语音能力用 mcp_voice_* 工具
   直接验证（GPT-SoVITS :9880 是真服务）。
asr_enabled=False：不加载 whisper（跟聊天链路无关）。
trace / checkpoint / sessions / token 台账 / reminders 全部指到 tests/_artifacts/，
   不写主人的 data/（唯一例外：唱歌产物落在 data/voice_out，那里只增不删）。
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
_local = ROOT / ".local-packages"
if _local.is_dir() and str(_local) not in sys.path:
    sys.path.append(str(_local))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("PYTHONIOENCODING", "utf-8")

#: 重跑时用 REALCHAIN_ART 指回同一份产物目录（结果才好合并）
ART = Path(os.environ.get("REALCHAIN_ART")
           or (ROOT / "tests" / "_artifacts" / time.strftime("realchain_%Y%m%d-%H%M%S")))
ART.mkdir(parents=True, exist_ok=True)
# 台账 / trace 都不许写主人的 data/
os.environ["DESKTOP_PET_TOKEN_LEDGER"] = str(ART / "token-usage.jsonl")

VOICE_OUT = ROOT / "data" / "voice_out"


def _voice_jobs() -> set:
    try:
        return {p.name for p in VOICE_OUT.glob("*.voicejob.json")}
    except OSError:
        return set()


def read_job(name: str) -> dict:
    try:
        return json.loads((VOICE_OUT / name).read_text(encoding="utf-8"))
    except Exception as e:  # noqa: BLE001
        return {"id": name, "state": "unreadable", "error": repr(e)}


def wait_jobs(names, timeout_s: float = 900.0, log=print) -> list:
    """轮询到终态。pending 期间本进程必须活着（job 是 daemon 线程）。"""
    out, deadline, last = [], time.time() + timeout_s, {}
    pending = list(names)
    while pending and time.time() < deadline:
        still = []
        for n in pending:
            j = read_job(n)
            st = j.get("state")
            if st != (last.get(n) or {}).get("state"):
                last[n] = j
                log("    [job] %s -> %s" % (n, st))
            if st in ("done", "failed"):
                out.append(j)
            elif st == "unreadable":
                out.append(j)
            else:
                still.append(n)
        pending = still
        if pending:
            time.sleep(2.0)
    for n in pending:
        j = read_job(n)
        j["_timed_out"] = True
        out.append(j)
    return out


#: 无头环境里被自动拒绝的高风险工具确认（生产里是弹窗等主人点）
DENIED_CONFIRMS: list = []


def _install_headless_confirm(cw_cls) -> None:
    """无头驱动必须替主人回答「危险工具确认弹窗」——否则 QDialog.exec_()
    会把整个事件循环挂住（没有显示器，点不了）。

    这里**一律拒绝**（返回 False），并把工具名记进 DENIED_CONFIRMS，
    报告里据此说明「哪些调用是被确认闸拦下的，而不是工具坏了」。
    """
    def _confirm(self, tool_name, args_json, *_a, **_k):
        DENIED_CONFIRMS.append(str(tool_name))
        self.log and None
        return False
    cw_cls._confirm_dangerous_tool = _confirm


class RealChain:
    """一条真实聊天链路。"""

    def __init__(self, level: int = 30, log=print):
        self.log = log
        self.level = level
        from app.core.platform.msvc_runtime import preload_system_msvc_runtime
        preload_system_msvc_runtime()

        from app.core.qt.qt_compat import QApplication
        self.app = QApplication.instance() or QApplication(sys.argv)

        from app.core.configuration.config import load_config
        self.cfg = load_config()

        # ---- 记忆：连**已经在跑**的 sidecar(:8788)，不自己拉子进程 ----
        from app.agents.memory.memory_client import MemoryClient, default_port
        self.memory = MemoryClient("http://127.0.0.1:%d" % default_port())
        health = {}
        try:
            health = self.memory.health(timeout=2.0) or {}
        except Exception as e:  # noqa: BLE001
            log("  [mem] health 失败: %r" % (e,))
        self.memory_health = health

        # ---- prompt 记忆通道（BrainController.__init__ 里那两行）----
        from app.agents.prompting.prompt_layer import (register_memory_block_provider,
                                            register_self_block_provider)
        register_memory_block_provider(
            lambda query="": self.memory.system_block(query))
        from app.agents.memory import self_memory
        register_self_block_provider(
            lambda: self_memory.stable_blocks(self.memory))

        # ---- 工具注册表（BrainController.__init__ 里那段）----
        import types
        from app.agents.tools import build_default_tools
        from app.modules.reminders.service import ReminderStore
        from app.modules.pet.state import PetState
        from app.modules.pet.works import ItemStore
        from app.agents.runtime.brain_controller import BrainController, _get_skill_text

        # 真实桌宠状态：从主人**存档的副本**读（level=30 / 好感=100 那种），
        # 不能用 PetState() 默认值 —— 默认好感 0 → quantize favor=LOW →
        # PostLLMStateGuard 会把每句「要不要…」都改写成罐头拒绝，
        # 那是 harness 的锅，不是产品行为。
        self.state = PetState()
        try:
            import shutil
            live = ROOT / "data" / "pet_state.json"
            if live.is_file():
                snap = ART / "pet_state.snapshot.json"
                shutil.copyfile(live, snap)
                from app.core.persistence.save import SaveStore
                self.state = SaveStore(path=snap, autosave_seconds=0).load()
                self.log("  [state] 读真实存档副本：%s"
                         % self.state.stats_summary())
                self.log("  [state] quantize=%s" % (self.state.quantize(),))
        except Exception as e:  # noqa: BLE001
            self.log("  [state] 读真实存档失败，退回默认值：%r" % (e,))
        self.reminders = ReminderStore(str(ART / "reminders.json"))
        foods_path = ROOT / "data" / "foods.json"
        items = ItemStore.load(foods_path) if foods_path.is_file() else None
        noop = lambda *_a, **_k: None  # noqa: E731
        self.registry = build_default_tools(
            state=self.state,
            reminders=self.reminders,
            memory=self.memory,
            items=items,
            hooks={"bubble": noop, "animation": noop,
                   "hide_bubble": noop, "alarm": noop},
            tavily_api_key=getattr(getattr(self.cfg, "brain", None),
                                   "tavily_api_key", None),
            skills_dir=str(ROOT / "skills"),
            cfg=self.cfg,
        )
        self.registry.seal_baseline()
        self.builtin_names = sorted(self.registry.names())

        # ---- MCP：直接调生产方法 _setup_mcp ----
        # object.__new__ 拿一个**没跑 __init__** 的 BrainController 实例：
        # 方法全是真方法（_setup_mcp / chat_context / shutdown_mcp），
        # 但 __init__ 的副作用（win_alarm.cleanup_stale 会 disarm 主人
        # 正在用的系统闹钟、proactive 线程、self_memory 迁移）一个都不执行。
        class _BrainShim(BrainController):
            def __init__(self):      # 故意不调 super().__init__（见上）
                pass

        self.brain_shim = _BrainShim()
        self.brain_shim.tool_registry = self.registry
        self.brain_shim._skill_text = _get_skill_text(ROOT) or ""
        self.mcp_registry = None
        if getattr(self.cfg, "mcp", None) and self.cfg.mcp.enabled:
            BrainController._setup_mcp(self.brain_shim, ROOT, self.cfg)
            self.mcp_registry = getattr(self.brain_shim, "mcp_registry", None)
            self._await_mcp()
        self.all_names = sorted(self.registry.names())
        self._brain_chat_context = lambda: BrainController.chat_context(
            self.brain_shim)

        # ---- 聊天窗本体（参数照 ui_controller._show_chat_window）----
        from app.agents.runtime.trace import TraceRecorder
        from app.agents.runtime.sessions import SessionStore
        self.trace = TraceRecorder(ART / "traces.db")
        self.sessions = SessionStore(ART / "pet_sessions.db")
        self.reply_box = []
        self.turns = []
        self._make_window()

    def _make_window(self, tag: str = "main") -> None:
        from app.agents.runtime.langchain_agent import LangChainAgentConfig
        from app.ui.chat_window import ChatWindow

        lc = getattr(self.cfg.brain, "langchain", None)
        # LangChainAgent 要求 session_id 已在 SessionStore 里（生产里由会话列表创建）
        _install_headless_confirm(ChatWindow)
        info = self.sessions.create("real-chain %s" % tag)
        self.session_id = info.session_id
        self.cw = ChatWindow(
            self.cfg.llm, self.cfg.character, self.cfg.sprite.directory,
            asr_enabled=False,
            registry=self.registry,
            context_provider=self._brain_chat_context,
            trace_recorder=self.trace,
            backend=getattr(self.cfg.brain, "backend", "standard"),
            langchain_cfg=LangChainAgentConfig(
                enable_checkpointer=getattr(lc, "enable_checkpointer", True),
                checkpoint_db=str(ART / "checkpoints.db"),
                max_iterations=getattr(lc, "max_iterations", 12),
                return_intermediate_steps=getattr(
                    lc, "return_intermediate_steps", True),
            ),
            tts=None,
            memory_store=self.memory,
            chat_cfg=self.cfg.chat,
            cwd=str(ROOT),
            session_id=info.session_id,
            session_store=self.sessions,
            skills_dir=str(ROOT / "skills"),
            state_provider=lambda: self.state,
            level_provider=lambda: self.level,
        )
        self.cw.reply_ready.connect(
            lambda text, emotion, tts: self.reply_box.append((text, time.time())))

    def restart_chat(self, tag: str) -> None:
        """开一个**全新** ChatWindow（新历史 / 新 checkpoint）——
        这样「记忆召回」只能靠 sidecar，不可能靠上下文里刚说过的话。"""
        try:
            self.cw.close()
            self.cw.deleteLater()
            self.app.processEvents()
        except Exception as e:  # noqa: BLE001
            self.log("  [restart] close: %r" % (e,))
        self.reply_box = []
        self._make_window(tag)
        self.log("  [restart] 新聊天窗 tag=%s history=%d"
                 % (tag, len(self.cw.history)))

    # -- MCP 启动等待 ------------------------------------------------------
    def _await_mcp(self, timeout_s: float = 120.0) -> None:
        deadline = time.time() + timeout_s
        last_n = -1
        while time.time() < deadline:
            n = len([x for x in self.registry.names() if x.startswith("mcp_")])
            if n > 0 and n == last_n:
                break
            last_n = n
            time.sleep(2.0)
        mcp = [x for x in self.registry.names() if x.startswith("mcp_")]
        self.log("  [mcp] 桥接 %d 个：%s" % (len(mcp), sorted(mcp)))

    # -- 一轮真实对话 ------------------------------------------------------
    def ask(self, text: str, timeout: float = 180.0) -> dict:
        """发一句话，等到 ChatWindow 收尾，记录真实回复/工具序列/耗时。"""
        self.reply_box.clear()
        jobs_before = _voice_jobs()
        hist_before = len(self.cw.history)
        t0 = time.time()
        self.cw._quick_send(text)
        deadline = t0 + timeout
        parsed_reply = None
        while time.time() < deadline:
            self.app.processEvents()
            time.sleep(0.02)
            if not self.cw._generating and len(self.cw.history) > hist_before \
                    and self.cw.history[-1].role == "assistant":
                break
        dur = time.time() - t0
        msg = self.cw.history[-1] if len(self.cw.history) > hist_before else None
        tools = list(getattr(msg, "tools", None) or []) if msg else []
        reply = (getattr(msg, "content", "") or "") if msg else ""
        if self.reply_box:
            parsed_reply = self.reply_box[-1][0]
        rec = {
            "input": text,
            "reply": reply,
            "reply_signal": parsed_reply,
            "tools": [{"name": n, "args": a, "result": r, "status": s}
                      for (n, a, r, s) in
                      [(t[0], t[1], t[2], t[3] if len(t) > 3 else "")
                       for t in tools]],
            "duration_s": round(dur, 2),
            "timed_out": bool(time.time() >= deadline),
            "new_voice_jobs": sorted(_voice_jobs() - jobs_before),
            "history_len": len(self.cw.history),
        }
        self.turns.append(rec)
        self.log("  [turn] %.1fs tools=%s reply=%r" % (
            dur, [t["name"] for t in rec["tools"]], reply[:60]))
        return rec

    def ledger(self) -> dict:
        """本进程发出的真实 API 用量（conftest 之外我们自己指了台账）。"""
        p = Path(os.environ.get("DESKTOP_PET_TOKEN_LEDGER", ""))
        rows, usage = [], {"requests": 0, "prompt_tokens": 0,
                           "completion_tokens": 0, "total_tokens": 0}
        if p.is_file():
            for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    d = json.loads(line)
                except Exception:  # noqa: BLE001
                    continue
                rows.append(d)
                usage["requests"] += 1
                for k in ("prompt_tokens", "completion_tokens", "total_tokens"):
                    v = d.get(k) or (d.get("usage") or {}).get(k) or 0
                    usage[k] += int(v or 0)
        return {"path": str(p), "rows": len(rows), "usage": usage,
                "sample": rows[:2]}

    def close(self) -> None:
        try:
            from app.agents.runtime.brain_controller import BrainController
            if self.mcp_registry is not None:
                BrainController.shutdown_mcp(self.brain_shim)
        except Exception as e:  # noqa: BLE001
            self.log("  [close] shutdown_mcp: %r" % (e,))
        try:
            self.cw.close()
        except Exception:  # noqa: BLE001
            pass
