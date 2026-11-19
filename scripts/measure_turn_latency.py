# -*- coding: utf-8 -*-
"""**真 API 端到端计时**：跑一整轮真实对话，把时间花在哪摊开。

回答三个问题：
  模型自己出一段回复要多久（这是下限）；
  一次**工具调用**要多久（工具链/MCP 有没有卡）；
  一整轮（模型 + 工具 + 最终回复）总共多久 —— 和「首句上屏」差多少。

它用**真实**的配置、真实的 MiniMax API、真实的工具注册表（含 MCP 桥接的真工具），
不 mock 任何东西。跑完会把这一轮的时间轴打出来。

用法：
    python scripts/measure_turn_latency.py                 # 默认一句闲聊
    python scripts/measure_turn_latency.py "今天好累"      # 指定用户输入
    python scripts/measure_turn_latency.py --timeout 300
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _bootstrap():
    """Qt 离屏 + 项目路径。"""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    sys.path.insert(0, str(ROOT))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("message", nargs="?", default="今天好累啊")
    ap.add_argument("--timeout", type=float, default=300.0)
    ap.add_argument("--follow", default="", help="接着再问一句（看缓存续写命中）")
    args = ap.parse_args()

    _bootstrap()
    from PyQt5.QtWidgets import QApplication
    _app = QApplication.instance() or QApplication([])

    from app.core.configuration.config import load_config
    from app.agents.runtime.brain_controller import BrainController
    from app.modules.pet.state import PetState

    cfg = load_config(str(ROOT / "config.yaml"))
    state = PetState.from_config()
    reminders = None

    t0 = time.time()
    brain = BrainController(ROOT, cfg, state, reminders)
    setup_s = time.time() - t0
    print("[准备] BrainController 就绪 %.1fs（MCP 桥接 + 工具注册表）" % setup_s)

    # MCP 是**后台**启动的 → 等它把工具桥接进来（否则这一轮测不到 MCP 工具）
    t_wait = time.time()
    while cfg.mcp.enabled and time.time() - t_wait < 30:
        names = set(brain.tool_registry.names() or [])
        if any(n.startswith("mcp_") for n in names):
            break
        time.sleep(0.5)
    print("[准备] 工具 %d 个（含 MCP %d 个）" % (
        len(brain.tool_registry.names() or []),
        len([n for n in (brain.tool_registry.names() or []) if n.startswith("mcp_")]),
    ))

    agent = brain.create_agent(thread_id="latency-measure")
    agent.set_companion_state(state)

    msgs = [{"role": "user", "content": args.message}]
    print("[提问] %s" % args.message)
    print("[开始] LangChain")

    t0 = time.time()
    first_text = None
    first_tool = None
    events = []
    def _handle(kind, payload):
        nonlocal first_text, first_tool
        now = time.time() - t0
        if kind == "text":
            txt = str(payload[0] or "")
            if first_text is None and txt.strip():
                first_text = now
            events.append({"t": round(now, 2), "kind": "text",
                           "len": len(txt), "preview": txt[:40]})
        elif kind == "tool":
            name = payload[0] if payload else "?"
            if first_tool is None:
                first_tool = now
            events.append({"t": round(now, 2), "kind": "tool", "name": str(name)})
        elif kind == "meta":
            pp = payload[0] if payload else {}
            ev = {"event": (pp or {}).get("event") if isinstance(pp, dict) else None}
            if isinstance(pp, dict) and pp.get("usage"):
                u = pp["usage"]
                ev["usage"] = {
                    "prompt": u.get("prompt_tokens"),
                    "completion": u.get("completion_tokens"),
                    "cache_hit": (u.get("cache_hit_tokens")
                                  or u.get("cache_hit")),
                    "cache_miss": (u.get("cache_miss_tokens")
                                   or u.get("cache_miss")),
                }
            events.append(dict(ev, t=round(now, 2), kind="meta"))
        elif kind == "done":
            events.append({"t": round(now, 2), "kind": "done"})

    def consume(event):
        p = event.payload
        if event.kind == "text": _handle("text", [p.get("text", "")])
        elif event.kind == "tool": _handle("tool", [p.get("tool_name", "")])
        elif event.kind == "completed": _handle("done", [])
        else: _handle("meta", [p])
    try:
        agent.run_sync_streaming(msgs, on_event=consume)
    except Exception as e:  # noqa: BLE001
        print("[异常] %s: %s" % (type(e).__name__, str(e)[:200]))

    # --- 第二轮（同一 agent、接着上一轮说）→ 看缓存续写的命中 ---
    if getattr(args, "follow", ""):
        msgs2 = msgs + [{"role": "assistant", "content": "（第一轮结束）"},
                       {"role": "user", "content": args.follow}]
        try:
            for kind, *payload in agent.run_sync(msgs2):
                if kind == "meta" and isinstance(payload[0], dict) and payload[0].get("usage"):
                    print("[第二轮 usage] %s" % payload[0]["usage"], flush=True)
        except Exception as e:  # noqa: BLE001
            print("[第二轮异常] %s" % e, flush=True)

    total = time.time() - t0
    print()
    print("=== 这一轮的时间轴 ===")
    for e in events:
        extra = e.get("name") or e.get("preview") or ""
        print("  %6.2fs  %-5s %s" % (e["t"], e["kind"], extra))
    print()
    print("首句文字  : %s" % ("%.2fs" % first_text if first_text else "（没有）"))
    _reg = getattr(brain, "tool_registry", None)
    _lvl = 7
    try:
        _lvl = int(getattr(state, "level", 7) or 7)
    except Exception:
        _lvl = 7
    _tools = _reg.to_openai_for_level(_lvl) if _reg is not None else []
    if _tools:
        import json as _json
        _blob = _json.dumps(_tools, ensure_ascii=False)
        print("工具 schema: %d 个 / %d 字符（粗估 %d token）"
              % (len(_tools), len(_blob), len(_blob) // 2.2))
    print("首次工具  : %s" % ("%.2fs" % first_tool if first_tool else "（没有）"))
    print("整轮总耗时: %.2fs" % total)
    agent.close()
    try:
        brain.stop_sidecar()
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
