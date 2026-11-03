# -*- coding: utf-8 -*-
"""单轮冒烟：确认 driver 的 ask() 真能等到 ChatWindow 收尾。"""
import json, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from real_chain_driver import RealChain

rc = RealChain()
t0 = time.time()
rec = rc.ask("你好呀，用一句话跟我打个招呼。", timeout=150)
print("ELAPSED %.1f" % (time.time() - t0))
print("REPLY:", json.dumps(rec["reply"], ensure_ascii=False)[:600])
print("SIGNAL:", json.dumps(rec["reply_signal"], ensure_ascii=False)[:200])
print("TOOLS:", rec["tools"])
print("LEDGER:", json.dumps(rc.ledger(), ensure_ascii=False)[:800])
rc.close()
