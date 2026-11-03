# -*- coding: utf-8 -*-
"""打印冒烟候选用例的工具 schema（不起 LLM，很快）。"""
from __future__ import annotations
import json, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

WANT = ["get_current_time", "system_info", "read_file", "read_text_file",
        "grep_files", "glob_files", "list_reminders", "add_reminder",
        "delete_reminder", "mcp_fs_fs_list_dir", "mcp_fs_fs_read_file",
        "mcp_voice_status", "mcp_aw_aw_status", "web_search", "remember_fact",
        "recall_memory", "browser", "fetch_url_text"]

def main() -> int:
    from real_chain_driver import RealChain
    rc = RealChain()
    tools = {t.name: t for t in rc.registry.tools_for_level(level=rc.level)}
    for n in WANT:
        t = tools.get(n)
        if t is None:
            print("MISSING:", n); continue
        p = t.parameters or {}
        print("== %s | desc=%s" % (n, (t.description or "")[:70].replace("\n", " ")))
        print("   required=%s props=%s" % (p.get("required"), list((p.get("properties") or {}).keys())))
    rc.close()
    return 0

raise SystemExit(main())
