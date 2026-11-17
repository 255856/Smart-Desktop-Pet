# -*- coding: utf-8 -*-
"""Bootstrap 探路：只造链路、不调模型。检查 registry / MCP / 记忆 / 工具可见性。"""
from __future__ import annotations
import json, sys, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from real_chain_driver import RealChain, ART


def main() -> int:
    t0 = time.time()
    rc = RealChain()
    print("boot %.1fs  artifacts=%s" % (time.time() - t0, ART))
    print("memory health:", json.dumps(rc.memory_health, ensure_ascii=False)[:300])
    print("builtin=%d all=%d" % (len(rc.builtin_names), len(rc.all_names)))
    vis = rc.registry.names(level=rc.level)
    print("visible(level=%d)=%d" % (rc.level, len(vis)))
    print("visible mcp:", sorted(n for n in vis if n.startswith("mcp_")))
    print("builtin names:", rc.builtin_names)
    # 工具 schema 是否下发（LangChain 侧拿到的 tool_spec）
    try:
        from app.agents.tool_schema import build_tool_specs  # 可能不存在
        print("tool_schema.build_tool_specs ok")
    except Exception as e:  # noqa: BLE001
        print("tool_schema probe:", repr(e))
    # system prompt（真实组装函数）
    try:
        ctx = rc.cw._cwd and rc._brain_chat_context()
        print("chat_context len:", len(ctx or ""))
    except Exception as e:  # noqa: BLE001
        print("chat_context FAIL:", repr(e))
    # 记忆块按 query 召回
    try:
        from app.agents.prompting.prompt_layer import get_memory_block
        blk = get_memory_block("主人叫什么名字")
        print("memory_block len=%d head=%r" % (len(blk or ""), (blk or "")[:120]))
    except Exception as e:  # noqa: BLE001
        print("memory_block FAIL:", repr(e))
    rc.close()
    print("closed ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
