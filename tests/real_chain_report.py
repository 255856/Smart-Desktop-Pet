# -*- coding: utf-8 -*-
"""把 results_*.json 渲染成验收报告表格（REPORT_tables.md）。判定表是人读出来的。"""
from __future__ import annotations
import glob, json, os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ART = Path(os.environ.get('REALCHAIN_ART') or sorted(glob.glob(str(ROOT/'tests'/'_artifacts'/'realchain_*')))[-1])
FENCE = chr(96)*3

VERDICTS = {
  "A1": ("无效", "harness 注入默认 PetState（好感 0 → favor=LOW）→ PostLLMStateGuard 把回复改写成罐头拒绝；换真实存档后 A1b 通过"),
  "A1b": ("通过", "同一句话 + 真实存档状态（favor=HIGH），7.4s 正常闲聊"),
  "A2": ("通过", "人设自述正确（大肥鱼），无工具，3.1s"),
  "A3": ("失败", "整轮 202s 才结束（ledger 相邻请求间隔 202.4s，配置 llm.timeout=60），我的 200s 窗口内 0 输出"),
  "A3b": ("失败", "指代丢失：问「它是什么颜色」→ 模型去调 take_screenshot_tool，没回答橘色"),
  "B1": ("通过", "web_search 真实联网成功；但第一次 60s 超时、重试才拿到，整轮 117.1s"),
  "B2": ("通过", "mcp_fetch_fetch 抓到 example.com 正文，14.1s"),
  "B3": ("失败", "read_file 读到别的项目的 README（Desktop/3D建模/freeworld3d/README.md）并当成答案讲"),
  "B4": ("失败", "grep_files/glob_files 默认根=~/Desktop，搜错目录，8 次工具调用后结论错"),
  "B5": ("通过", "remember_fact + system_info 都真实执行，32.6s"),
  "B6": ("通过", "MCP(aw) + 内建 get_current_time 混用，33.3s"),
  "C1": ("通过/失败", "第 1 次（同窗口）通过：remember_fact 写入 12.4s；第 2 次（新进程）卡死 150s"),
  "C2": ("通过", "换话题正常，5.0s，不误调记忆工具"),
  "C3": ("通过", "两条都通过：同窗口 2.5s；全新进程 6.3s 答出「冰美式加两份浓缩」→ sidecar 召回真实可用"),
  "D1": ("失败", "sing(song=月亮代表我的心,start=10,end=22)：两个 cover job 一直 pending（updated==created），RVC 子进程 0 CPU"),
  "D2": ("失败", "url=本机 127.0.0.1 直链（排除外网下载慢）：job 300s 仍 pending，卡在同一条 RVC 探针子进程"),
  "D3": ("失败", "lyrics 模式只要 GPT-SoVITS，job 同样 300s pending —— 卡点是 RVC 探针（voice_server.py:749-758）不是 TTS"),
  "D4": ("通过", "48s 内 job=failed，如实报「没找到…不会用自己编的词冒充」，没有编词 —— 找歌/拒绝链路是好的"),
  "E1": ("失败", "整轮卡死 200s，0 输出，无工具调用记录"),
  "E2": ("通过", "输入句号：给了角色化回应，没有崩"),
  "E3": ("通过", "约 7800 字超长输入：一句话正确总结，没有截断错误/卡死"),
  "F1": ("通过", "get_current_time：空参 schema，返结构化 now"),
  "F2": ("通过", "system_info：空参，返 os/cpu/内存/磁盘 JSON"),
  "F3": ("失败", "read_file(path=README.md) 被拒「路径必须在用户主目录下」——_file.py:27 不认 cwd/白名单"),
  "F4": ("通过", "grep_files 指定 directory 后 18 处命中（_filesearch.py:61 认白名单）"),
  "F5": ("通过", "mcp_fs_fs_list_dir 列出 46 项，MCP 桥接正常"),
  "F6": ("通过", "mcp_voice_status 只读探测：TTS :9880 在线、RVC 解释器就绪"),
  "F7": ("通过", "mcp_aw_aw_status 返 aw-server v0.14.1 在线"),
  "F8": ("通过", "delete_reminder 缺参 → bad_args 并提示必填项（拒绝路径正常）"),
  "F9": ("通过/待查", "add_reminder 写入成功；但声称「已加系统级兜底」，schtasks 查不到 desktop-pet-alarm-* 任务"),
  "F10": ("通过", "list_reminders 读回刚写的那条"),
}

def cell(s, n=110):
    return (s or '').replace('|', '/').replace(chr(10), ' ')[:n]

def main():
    rows = []
    for p in sorted(ART.glob('results*.json')):
        d = json.loads(p.read_text(encoding='utf-8'))
        for r in d['rows']:
            r['_src'] = p.name
            rows.append(r)
    order = {k: i for i, k in enumerate(VERDICTS)}
    rows.sort(key=lambda r: (order.get(r['id'], 99), r.get('_src', '')))
    out = []
    w = out.append
    w('# 桌宠「聊天窗链路」真实功能测试 —— 结果表')
    w('')
    w('- 产物目录：`%s`' % ART)
    w('- 用例行数：**%d**' % len(rows))
    w('')
    w('| # | 类别 | 输入（截断） | 实际回复（截断） | 工具序列 | 耗时 | 判定 | 依据 |')
    w('|---|---|---|---|---|---|---|---|')
    seen = {}
    for i, r in enumerate(rows, 1):
        v, note = VERDICTS.get(r['id'], ('待判', ''))
        seen[r['id']] = seen.get(r['id'], 0) + 1
        if seen[r['id']] > 1:
            r = dict(r, id='%s(第%d次)' % (r['id'], seen[r['id']]))
        w('| %s | %s | %s | %s | %s | %ss | **%s** | %s |' % (
            r['id'], r['cat'].split(' ')[0], cell(r['input'], 60), cell(r.get('actual'), 110),
            cell(', '.join(r.get('tool_seq') or []) or '—', 70), r.get('duration_s'), v, cell(note, 150)))
    w('')
    w('## 3.1 唱歌任务终态（.voicejob.json 原文，_timed_out=true 表示 300s 内没到终态）')
    w('')
    w(FENCE + 'json')
    for r in rows:
        for j in (r.get('voice_jobs') or []):
            w(json.dumps(j, ensure_ascii=False))
    w(FENCE)
    w('')
    w('## 3.2 工具冒烟（schema vs 返回）')
    w('')
    w('| 工具 | 入参 | schema(required/props) | 返回（截断） | status | 与 schema 一致 |')
    w('|---|---|---|---|---|---|')
    for r in rows:
        if not r['cat'].startswith('F'):
            continue
        sch = r.get('schema') or {}
        ok = '是' if r.get('status') == 'ok' else ('是（按 schema 拒绝）' if r.get('error_code') in ('bad_args', 'tool_error') else '否')
        w('| `%s` | `%s` | %s / %s | %s | %s | %s |' % (
            r['input'].split('(')[0], cell(r['input'], 70), sch.get('required'), sch.get('props'),
            cell(r.get('actual'), 150), r.get('status'), ok))
    w('')
    (ART / 'REPORT_tables.md').write_text(chr(10).join(out), encoding='utf-8')
    print('wrote', ART / 'REPORT_tables.md', len(rows), 'rows')

if __name__ == '__main__':
    main()
