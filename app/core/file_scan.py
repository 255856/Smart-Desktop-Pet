"""Bounded traversal used by local and MCP file search."""
from contextvars import ContextVar
from functools import lru_cache
import fnmatch
import os
from pathlib import Path
import time

cancel_check = ContextVar("file_scan_cancel_check", default=None)
SKIP_DIRS = frozenset({".git", ".venv", "venv", "node_modules", "__pycache__",
                       ".pytest_cache", ".ruff_cache", ".local-packages", "weights",
                       "model_weights", "tts_cache", "site-packages"})


def glob_matches(relative: str, pattern: str) -> bool:
    parts = pattern.replace("\\", "/").split("/")
    if (len(pattern) > 1024 or len(parts) > 64 or pattern.startswith(("/", "\\"))
            or ".." in parts or ":" in pattern):
        raise ValueError("搜索模式必须是根目录内的相对路径")
    names = relative.replace("\\", "/").split("/")
    if os.name == "nt":
        parts, names = [p.lower() for p in parts], [p.lower() for p in names]

    @lru_cache(None)
    def matches(i, j):
        if i == len(parts):
            return j == len(names)
        if parts[i] == "**":
            return matches(i + 1, j) or (j < len(names) and matches(i, j + 1))
        return j < len(names) and fnmatch.fnmatchcase(names[j], parts[i]) and matches(i + 1, j + 1)

    return matches(0, 0)


def walk(base: Path, state: dict, *, max_entries=20000, seconds=8.0, cancelled=None, skip_dirs=SKIP_DIRS):
    state.setdefault("visited", 0)
    state.setdefault("truncated", False)
    state.setdefault("skipped", 0)
    state["root"] = str(base)
    deadline = time.monotonic() + seconds
    check = cancelled or cancel_check.get()
    stack = [base]
    while stack:
        directory = stack.pop()
        state["last"] = str(directory)
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    if (state["visited"] >= max_entries or time.monotonic() >= deadline
                            or (check and check())):
                        state["truncated"] = True
                        state["reason"] = "取消或遍历预算耗尽"
                        return
                    state["visited"] += 1
                    try:
                        if entry.is_symlink() or (getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0) & 0x400):
                            state["skipped"] += 1
                            continue
                        is_dir = entry.is_dir(follow_symlinks=False)
                        if is_dir and entry.name.lower() in skip_dirs:
                            state["skipped"] += 1
                            continue
                        path = Path(entry.path)
                        yield path
                        if is_dir:
                            stack.append(path)
                    except OSError:
                        state["skipped"] += 1
        except OSError:
            state["truncated"] = True
            state["reason"] = "部分目录无法读取"


def scan_summary(state: dict) -> str:
    incomplete = "；尚未搜索完，结果不完整" if state.get("truncated") else ""
    return (f"已搜索范围：{state.get('root', '')}，检查 {state.get('visited', 0)} 个条目"
            f"，最近目录 {state.get('last', '')}；跳过 {state.get('skipped', 0)} 项缓存、依赖或链接{incomplete}。")
