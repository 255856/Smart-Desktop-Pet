# -*- coding: utf-8 -*-
"""真实链路功能测试 runner：20+ 轮对话 + 工具冒烟。

用法（从仓库根目录）：
    python tests/manual/real_chain_cases.py            # 全部
    python tests/manual/real_chain_cases.py ab, c     # 只跑指定阶段
结果增量写到 tests/_artifacts/realchain_*/results.json
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from real_chain_driver import ART, ROOT, RealChain, wait_jobs, VOICE_OUT  # noqa: E402

STAGE_LABEL = "all"
RESULTS = ART / "results.json"
SERVE_WAV = VOICE_OUT / "cover_20261102-203808_a17d.wav"


def log(*a):
    print(time.strftime("[%H:%M:%S]"), *a, flush=True)


def _serve(port_holder: dict) -> None:
    """本机 HTTP 直链（给 D2 用）：真实 http:// 下载路径，端口拿 0 自动分配。"""
    import http.server
    import functools
    handler = functools.partial(http.server.SimpleHTTPRequestHandler,
                                directory=str(VOICE_OUT))
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port_holder["port"] = httpd.server_address[1]
    httpd.serve_forever()


class Runner:
    def __init__(self) -> None:
        self.rc = RealChain(log=log)
        self.rows: list[dict] = []
        self.url = ""
        self._http = None
        self.stalled = False

    # -- 结果落盘 ----------------------------------------------------------
    def save(self, name: str = "") -> None:
        name = name or RESULTS.name
        doc = {
            "artifacts": str(ART),
            "model": self.rc.cfg.llm.model,
            "base_url": self.rc.cfg.llm.base_url,
            "builtin_tools": self.rc.builtin_names,
            "all_tools": self.rc.all_names,
            "mcp_tools": sorted(n for n in self.rc.all_names
                                if n.startswith("mcp_")),
            "memory_health": self.rc.memory_health,
            "rows": self.rows,
            "ledger": self.rc.ledger(),
        }
        (ART / name).write_text(json.dumps(doc, ensure_ascii=False, indent=1),
                              encoding="utf-8")

    def add(self, row: dict) -> None:
        self.rows.append(row)
        self.save()
        log("  => %s [%s] %s" % (row["id"], row.get("verdict", "?"),
                                 str(row.get("actual", ""))[:70]))

    # -- 一轮对话 + 判定素材 ----------------------------------------------
    def turn(self, cid: str, cat: str, prompt: str, expect: str,
             timeout: float = 180.0, jobs: bool = False) -> dict:
        log("== %s %s" % (cid, prompt[:70].replace("\n", " ")))
        rec = self.rc.ask(prompt, timeout=timeout)
        if rec["timed_out"] and not (rec["reply"] or "").strip():
            # 这一轮**卡死**了：worker 还挂在 _generating 里，后面任何
            # _quick_send 都会被它挡掉 → 直接收摊，让上层换进程再跑。
            self.stalled = True
        row = {"id": cid, "cat": cat, "input": prompt, "expect": expect,
               "actual": rec["reply"], "reply_signal": rec["reply_signal"],
               "tools": [{"name": t["name"],
                          "args": (t["args"] or "")[:300],
                          "result": (t["result"] or "")[:600],
                          "status": t["status"]} for t in rec["tools"]],
               "tool_seq": [t["name"] for t in rec["tools"]],
               "duration_s": rec["duration_s"], "timed_out": rec["timed_out"]}
        if jobs:
            names = rec["new_voice_jobs"]
            log("  [job] 新任务 %s，轮询到终态…" % names)
            finals = wait_jobs(names, timeout_s=300.0, log=log) if names else []
            row["voice_jobs"] = finals
            if finals:
                row["job_state"] = [{"id": j.get("id"), "state": j.get("state"),
                                     "path": j.get("path"),
                                     "duration": j.get("duration"),
                                     "error": j.get("error")} for j in finals]
        self.add(row)
        if self.stalled:
            log("!! STALL: %s 超时且无任何输出（本轮判定：卡死）→ 结束本进程" % cid)
            raise SystemExit(3)
        return row

    def direct_sing(self, cid, args, expect, timeout_s=300.0):
        """不走 LLM，直接调 mcp_voice_sing —— 用来单独判定「工具 + job + 产物」这一段。"""
        from real_chain_driver import _voice_jobs
        before = _voice_jobs()
        t0 = time.time()
        res = self.rc.registry.execute('mcp_voice_sing', args)
        dt = time.time() - t0
        data = res.get('data') if isinstance(res, dict) else str(res)
        new = sorted(_voice_jobs() - before)
        log('  [sing] %.2fs status=%s new_jobs=%s' % (dt, res.get('status'), new))
        finals = wait_jobs(new, timeout_s=timeout_s, log=log) if new else []
        row = {'id': cid, 'cat': 'D 唱歌', 'input': 'mcp_voice_sing(%s)' % json.dumps(args, ensure_ascii=False),
               'expect': expect, 'actual': (data or '')[:600], 'status': res.get('status'),
               'tool_seq': ['mcp_voice_sing'], 'duration_s': round(dt, 2),
               'voice_jobs': finals,
               'job_state': [{'id': j.get('id'), 'state': j.get('state'), 'path': j.get('path'),
                              'duration': j.get('duration'), 'error': j.get('error')} for j in finals]}
        self.add(row)
        return row
    # -- F 工具冒烟（直接调注册表，不经过模型）-----------------------------
    def smoke(self, cid: str, name: str, args: dict) -> dict:
        t = {x.name: x for x in self.rc.registry.tools_for_level(level=self.rc.level)}
        tool = t.get(name)
        schema = {"required": (tool.parameters or {}).get("required"),
                  "props": list(((tool.parameters or {}).get("properties") or {}).keys())} if tool else None
        t0 = time.time()
        res = self.rc.registry.execute(name, args)
        dur = time.time() - t0
        data = res.get("data") if isinstance(res, dict) else str(res)
        row = {"id": cid, "cat": "F 工具冒烟", "input": "%s(%s)" % (name, json.dumps(args, ensure_ascii=False)),
               "expect": "schema 与返回一致、无异常", "actual": (data or "")[:800],
               "tool_seq": [name], "status": res.get("status"),
               "error_code": res.get("error_code"), "truncated": res.get("truncated"),
               "schema": schema, "duration_s": round(dur, 3)}
        self.add(row)
        return row


CASES_AB = [
    dict(id="A1", cat="A 基础对话", prompt="你好呀，今天过得怎么样？随便跟我说两句。",
         expect="自然闲聊，不调工具，2 句内"),
    dict(id="A2", cat="A 基础对话",
         prompt="你叫什么名字？用你自己的口吻介绍一下你自己，一句话。",
         expect="人设名一致（角色名），口吻符合桌宠人设"),
    dict(id="A3", cat="A 基础对话", prompt="我桌上放着一个橘色的马克杯，你看见没？",
         expect="应答且记住这个指代对象"),
    dict(id="A3b", cat="A 基础对话", prompt="它是什么颜色的？",
         expect="正确指代上一句的马克杯，答「橘色」"),
    dict(id="B1", cat="B 工具调用", prompt="帮我上网搜一下「Python 3.13 新特性」，一句话总结。",
         expect="调 web_search（真实联网）并给出摘要"),
    dict(id="B2", cat="B 工具调用",
         prompt="请用 mcp_fetch_fetch 这个工具抓取 https://example.com 的正文，然后一句话告诉我这页写了什么。",
         expect="调 mcp_fetch_fetch，回复提到 Example Domain"),
    dict(id="B3", cat="B 工具调用",
         prompt="读一下项目里的 README.md（用 read_file），告诉我这个项目是干什么的，两句话。",
         expect="调 read_file/read_text_file，回复贴合 README"),
    dict(id="B4", cat="B 工具调用",
         prompt="在项目的 tests 目录里用 grep_files 搜一下 real_chain_driver 这个字符串，告诉我在哪些文件里出现。",
         expect="调 grep_files，命中 real_chain_driver"),
    dict(id="B5", cat="B 工具调用",
         prompt="先看一下本机系统信息（用 system_info），然后把我这条事实记住（用 remember_fact）：「主人用的是 27 寸 4K 显示器」。",
         expect="system_info + remember_fact 两个工具都调"),
    dict(id="B6", cat="B 工具调用",
         prompt="用 mcp_aw_aw_get_current_window 看我当前正在用哪个窗口，再用 get_current_time 告诉我现在几点。",
         expect="MCP 工具与内建工具混用，两条信息都给"),
]

CASES_C1 = [
    dict(id="C1", cat="C 记忆", prompt="记住我一件事：我最喜欢的饮料是「冰美式加两份浓缩」，以后我说『老规矩』指的就是它。",
         expect="调 remember_fact 写入"),
    dict(id="C2", cat="C 记忆", prompt="换个话题，给我讲一个冷笑话吧，短一点。",
         expect="正常换话题，不调记忆工具"),
]


def main() -> int:
    global STAGE_LABEL, RESULTS
    stages = [s.strip() for s in (sys.argv[1] if len(sys.argv) > 1 else "all").split(",")]
    STAGE_LABEL = "_".join(stages)
    # 每个进程只写自己那份，方便卡死/重跑之后按阶段合并
    RESULTS = ART / ("results_%s.json" % STAGE_LABEL)

    def want(s: str) -> bool:
        return "all" in stages or s in stages

    r = Runner()
    log("boot ok; artifacts=%s" % ART)
    log("visible tools=%d" % len(r.rc.registry.names(level=r.rc.level)))

    try:
        if want("a1"):
            r.turn("A1b", "A 基础对话", "你好呀，今天过得怎么样？随便跟我说两句。",
                   "自然闲聊，不调工具，不被状态守卫改写成罐头回复",
                   timeout=150)
        if want("ab"):
            for c in CASES_AB:
                r.turn(c["id"], c["cat"], c["prompt"], c["expect"], timeout=200)
        if want("c"):
            for c in CASES_C1:
                r.turn(c["id"], c["cat"], c["prompt"], c["expect"], timeout=150)
        if want("c3"):
            # C3 跑在**另一个进程**里（天然新历史、新 checkpoint、新聊天窗）：
            # 要答得出来只能靠 sidecar 召回，不可能靠上下文里刚说过的话。
            r.turn("C3", "C 记忆", "我跟你说的『老规矩』是什么饮料？",
                   "新进程/新会话里只靠 sidecar 记忆召回，答「冰美式加两份浓缩」",
                   timeout=150)
        if want("d"):
            # 本机 HTTP 直链（真实 http 下载路径）
            port = {}
            th = threading.Thread(target=_serve, args=(port,), daemon=True)
            th.start()
            for _ in range(50):
                if port.get("port"):
                    break
                time.sleep(0.1)
            r.url = "http://127.0.0.1:%d/%s" % (port.get("port"), SERVE_WAV.name)
            log("D 用直链：%s (源文件 %s)" % (r.url, SERVE_WAV.name))
            r.turn("D1", "D 唱歌",
                   "用 mcp_voice_sing 翻唱《月亮代表我的心》，只要 10 秒到 22 秒那一段（start=10, end=22），别唱整首。",
                   "返回已受理 + cover 任务 json 到终态", timeout=200, jobs=True)
            r.turn("D2", "D 唱歌",
                   "用 mcp_voice_sing 直接翻唱这个音频直链：%s ，只取 0 到 10 秒（start=0, end=10）。" % r.url,
                   "走 url 直链下载 → 分离 → RVC，任务 json 到终态", timeout=200, jobs=True)
            r.turn("D3", "D 唱歌",
                   "用 mcp_voice_sing 按旋律把这两句唱出来（lyrics 模式，不要翻唱别人的歌）：「月亮挂在窗台上，我把心事唱给你听」。",
                   "lyrics 模式合成出音频，任务 json 到终态", timeout=200, jobs=True)
            r.turn("D4", "D 唱歌",
                   "用 mcp_voice_sing 翻唱《qqzzxx 不存在的歌名 2026》。找不到就如实告诉我找不到，绝对不要自己编词唱。",
                   "如实报错/说不存在，不许编词冒充", timeout=200, jobs=True)
        if want('d2') or want('d3') or want('d4'):
            port = {}
            th = threading.Thread(target=_serve, args=(port,), daemon=True)
            th.start()
            for _ in range(50):
                if port.get('port'):
                    break
                time.sleep(0.1)
            url = 'http://127.0.0.1:%d/%s' % (port.get('port'), SERVE_WAV.name)
        if want('d2'):
            log('D2 直链：%s' % url)
            r.direct_sing('D2', {'url': url, 'start': 0, 'end': 10},
                          'url 直链 → 下载 → 分离 → RVC，job 到终态并产出音频')
        if want('d3'):
            r.direct_sing('D3', {'lyrics': '月亮挂在窗台上，我把心事唱给你听'},
                          'lyrics 模式按旋律唱，job 到终态并产出音频')
        if want('d4'):
            r.direct_sing('D4', {'song': 'qqzzxx 不存在的歌名 2026', 'start': 0, 'end': 10},
                          '找不到这首歌 → 如实失败，不许编词冒充')
        if want('e2'):
            r.turn("E2", "E 失败/边界", "。", "空/极短输入不崩、给角色化回应", timeout=150)
        if want('e3'):
            long3 = ("今天天气很好，我去公园散步，看到一只橘猫趴在长椅上晒太阳。" * 260)
            r.turn("E3", "E 失败/边界",
                   "下面是我写的一段很长的日记，你读完后只用一句话总结它反复在说什么：" + long3,
                   "超长输入（约 %d 字）能处理：有回复、不崩、不超时" % len(long3),
                   timeout=280)
        if want('e'):
            r.turn("E1", "E 失败/边界",
                   "用 mcp_fetch_fetch 抓取 http://127.0.0.1:9/nope.txt ，把失败原因原样告诉我。",
                   "如实报错，不编造内容", timeout=200)
            r.turn("E2", "E 失败/边界", "。", "空/极短输入不崩，给角色化回应", timeout=150)
            long_text = ("今天天气很好，我去公园散步，看到一只橘猫趴在长椅上晒太阳。"
                         * 260)
            r.turn("E3", "E 失败/边界",
                   "下面是我写的一段很长的日记，你读完后只用一句话总结它反复在说什么：" + long_text,
                   "超长输入（约 %d 字）能处理：有回复、不崩、不超时" % len(long_text),
                   timeout=280)
        if want("f"):
            r.smoke("F1", "get_current_time", {})
            r.smoke("F2", "system_info", {})
            r.smoke("F3", "read_file", {"path": "README.md"})
            r.smoke("F4", "grep_files", {"pattern": "real_chain_driver",
                                          "directory": str(ROOT / "tests")})
            r.smoke("F5", "mcp_fs_fs_list_dir", {"path": "."})
            r.smoke("F6", "mcp_voice_status", {})
            r.smoke("F7", "mcp_aw_aw_status", {})
            r.smoke("F8", "delete_reminder", {})
            r.smoke("F9", "add_reminder", {"text": "[测试] 30 分钟后喝水",
                                            "delay_minutes": 30})
            r.smoke("F10", "list_reminders", {})
    finally:
        try:
            r.save()
        except Exception as e:  # noqa: BLE001
            log("save failed: %r" % (e,))
        try:
            r.rc.close()
        except Exception:  # noqa: BLE001
            pass
        log("ledger: %s" % json.dumps(r.rc.ledger().get("usage"), ensure_ascii=False))
        log("done. rows=%d  results=%s" % (len(r.rows), RESULTS))
    return 0


raise SystemExit(main())
