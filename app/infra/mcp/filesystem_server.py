"""示例 MCP server：filesystem 沙箱访问。"""
from __future__ import annotations

import argparse
import json
import logging
import sys
import threading
from itertools import islice
from pathlib import Path

from app.agents.tools._core import is_under_any
from app.core.file_scan import walk, glob_matches, scan_summary

log = logging.getLogger(__name__)


def _force_utf8_stdio() -> None:
    """把 stdin/stdout 强制成 UTF-8。

    MCP stdio 传输规定 JSON-RPC 用 UTF-8。Python 在 Windows 上默认按
    locale 编码读写管道，子进程里 ensure_ascii=False 输出中文文件名会
    UnicodeEncodeError。这里在写任何东西之前先把标准流 reconfig 掉。
    """
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except Exception:  # noqa: BLE001
            pass


_force_utf8_stdio()


# MCP server 注册的工具列表
TOOLS = [
    {
        "name": "fs_read_file",
        "description": "读取一个文本文件（最多 2000 字符）。仅允许沙箱目录。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "文件路径"},
            },
            "required": ["path"],
        },
    },
    {
        "name": "fs_list_dir",
        "description": "列出一个目录的文件。仅允许沙箱目录。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "目录路径"},
            },
            "required": ["path"],
        },
    },
    {
        "name": "fs_search_files",
        "description": "在沙箱内按 glob 模式搜索文件。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pattern": {"type": "string", "description": "glob 模式，如 *.txt"},
                "root": {"type": "string", "description": "搜索根目录（沙箱内）"},
            },
            "required": ["pattern"],
        },
    },
]


def is_in_allowed(path: str, allowed_roots: list[Path]) -> bool:
    """检查 path 是否在沙箱里。"""
    return bool(isinstance(path, str) and path.strip()
                and is_under_any(Path(path), allowed_roots))


def _error(text: str) -> dict:
    return {"isError": True, "content": [{"type": "text", "text": text}]}


def handle_call(name: str, arguments: dict,
                allowed_roots: list[Path], cancelled=None) -> dict:
    """处理 tools/call，返回 MCP 格式 result。"""
    if not isinstance(arguments, dict):
        return _error("错误：arguments 必须是对象")
    if name == "fs_read_file":
        path = arguments.get("path", "")
        if not is_in_allowed(path, allowed_roots):
            return _error(f"错误：路径不在沙箱内：{path}")
        p = Path(path)
        if not p.is_file():
            return _error(f"错误：不是文件：{path}")
        try:
            with p.open(encoding="utf-8", errors="replace") as stream:
                text = stream.read(2001)
            if len(text) > 2000:
                text = text[:2000] + "\n…（仅显示前 2000 字符）"
            return {"content": [{"type": "text", "text": text}]}
        except Exception as e:  # noqa: BLE001
            return _error(f"读取失败：{e}")

    if name == "fs_list_dir":
        path = arguments.get("path", "")
        if not is_in_allowed(path, allowed_roots):
            return _error(f"错误：路径不在沙箱内：{path}")
        p = Path(path)
        if not p.is_dir():
            return _error(f"错误：不是目录：{path}")
        try:
            entries = sorted(islice(p.iterdir(), 51), key=lambda x: x.name)
            count = str(len(entries)) if len(entries) <= 50 else "至少 51"
            lines = [f"{'📁' if e.is_dir() else '📄'} {e.name}" for e in entries[:50]]
            return {"content": [{
                "type": "text",
                "text": f"{path} 共 {count} 项（最多显示 50 项）：\n" + "\n".join(lines),
            }]}
        except Exception as e:  # noqa: BLE001
            return _error(f"列目录失败：{e}")

    if name == "fs_search_files":
        pattern = arguments.get("pattern", "")
        root = arguments.get("root", "")
        if not root:
            # 默认搜第一个沙箱根
            root = str(allowed_roots[0]) if allowed_roots else ""
        if not is_in_allowed(root, allowed_roots):
            return _error(f"错误：根目录不在沙箱内：{root}")
        try:
            matches = []
            scan_state = {}
            glob_matches("", pattern)
            for p in walk(Path(root), scan_state, cancelled=cancelled):
                if glob_matches(p.relative_to(root).as_posix(), "**/" + pattern) and is_in_allowed(str(p), allowed_roots):
                    matches.append(str(p))
                    if len(matches) >= 50:
                        scan_state["truncated"] = True
                        break
            return {"content": [{
                "type": "text",
                "text": f"找到 {len(matches)} 个匹配（最多显示 50 项）：\n" + "\n".join(matches) + "\n" + scan_summary(scan_state),
            }]}
        except Exception as e:  # noqa: BLE001
            return _error(f"搜索失败：{e}")

    return _error(f"未知工具：{name}")


def run_server(allowed_roots: list[Path]) -> None:
    """主循环：stdin 一行行读 JSON-RPC，stdout 输出。"""
    log.info("MCP filesystem_server 启动，roots=%s",
             [str(r) for r in allowed_roots])
    pending = {}
    pending_lock = threading.Lock()

    def run_call(req_id, name, args, stop):
        try:
            send(req_id, handle_call(name, args, allowed_roots, stop.is_set))
        finally:
            with pending_lock:
                pending.pop(req_id, None)
    while True:
        line = sys.stdin.readline()
        if not line:
            break
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        req_id = msg.get("id")
        method = msg.get("method", "")
        params = msg.get("params", {}) or {}
        if method == "notifications/cancelled":
            with pending_lock:
                stop = pending.get(params.get("requestId"))
            if stop is not None:
                stop.set()
            continue

        # initialize
        if method == "initialize":
            result = {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "filesystem_server",
                               "version": "1.0.0"},
            }
            send(req_id, result)
            continue
        if method == "notifications/initialized":
            continue
        if method == "tools/list":
            send(req_id, {"tools": TOOLS})
            continue
        if method == "tools/call":
            name = params.get("name", "")
            args = params.get("arguments", {}) or {}
            with pending_lock:
                if len(pending) >= 8:
                    send(req_id, _error("请求过多，请等待当前搜索结束"))
                    continue
                stop = threading.Event()
                pending[req_id] = stop
            threading.Thread(target=run_call, args=(req_id, name, args, stop), daemon=True).start()
            continue
        if req_id is not None:
            send(req_id, None, error={"code": -32601,
                                        "message": f"未知方法：{method}"})


_OUTPUT_LOCK = threading.Lock()


def send(req_id, result=None, error=None) -> None:
    msg = {"jsonrpc": "2.0", "id": req_id}
    if error is not None:
        msg["error"] = error
    else:
        msg["result"] = result
    with _OUTPUT_LOCK:
        sys.stdout.write(json.dumps(msg, ensure_ascii=False) + "\n")
        sys.stdout.flush()


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--root", action="append", default=[],
                   help="沙箱根目录（可多个）")
    args = p.parse_args()
    if not args.root:
        args.root = ["./data"]
    allowed = [Path(r).resolve() for r in args.root]
    run_server(allowed)


if __name__ == "__main__":
    main()
