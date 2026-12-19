"""回收一个由当前用户核对的普通文件，永不降级为永久删除。"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import os
import stat
import sys

from . import _filesearch
from app.agents.runtime.events import current_recycle_target
from ._core import Tool, ToolResult, is_under_any


@dataclass(frozen=True)
class Target:
    path: Path
    device: int
    inode: int
    size: int
    modified: int
    created: int

    def matches(self):
        try:
            return self == prepare(str(self.path))
        except ValueError:
            return False

    def review(self):
        return (f"移入 Windows 回收站\n\n完整路径　{self.path}\n大小　{self.size:,} 字节\n\n"
                "只处理这一个文件。可从回收站还原，清空回收站后可能无法恢复。"
                "目标变化或系统无法回收时停止，不改用永久删除。")


def prepare(path):
    if not isinstance(path, str) or not path.isprintable() or path.startswith(("\\\\", "//")):
        raise ValueError("请指定一个本地文件的完整路径。")
    p = Path(path)
    if (not p.is_absolute() or ".." in p.parts or ":" in str(p)[len(p.drive):]
            or p.is_reserved() or any(part.endswith((" ", ".")) for part in p.parts[1:])):
        raise ValueError("请指定一个本地文件的完整路径。")
    try:
        s = p.lstat()
        if (not stat.S_ISREG(s.st_mode) or s.st_nlink != 1 or not s.st_ino
                or getattr(s, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or p.resolve(strict=True) != p or not is_under_any(p, _filesearch.safe_roots())):
            raise ValueError("仅能回收允许目录内的单个普通文件，不能处理目录、链接或重定向路径。")
        if sys.platform == "win32":
            import ctypes
            if ctypes.windll.kernel32.GetDriveTypeW(p.anchor) != 3:
                raise ValueError("只支持本机固定磁盘上的文件。")
        return Target(p, s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
    except (OSError, RuntimeError) as exc:
        raise ValueError("没有找到可核对的文件，请检查完整路径。") from exc


def requested_target(path, request):
    """只为明确提及桌面的请求解析原文中的文件名，避免发送整个桌面列表。"""
    if not isinstance(path, str) or not path or not path.isprintable():
        raise ValueError("请指定一个本地文件。")
    if Path(path).is_absolute():
        return prepare(path)
    if ("桌面" not in request or Path(path).name != path or path in (".", "..")
            or path.casefold() not in request.casefold() or ":" in path):
        raise ValueError("请指定完整路径，或明确说出桌面上的文件名。")
    desktop = Path(os.environ.get("USERPROFILE") or Path.home()) / "Desktop"
    try:
        matches = [p for p in desktop.iterdir() if path.casefold() in (p.name.casefold(), p.stem.casefold())]
    except OSError as exc:
        raise ValueError("未找到桌面目录，请提供文件完整路径。") from exc
    if len(matches) != 1:
        raise ValueError("桌面上没有唯一匹配的文件，请提供带扩展名的完整文件名。")
    return prepare(str(matches[0]))


def recycle_file(path):
    from app.agents.runtime.events import current_run_context, current_tool_grant, args_digest
    from app.core.execution_context import current_request_cancel
    from app.infra.windows_recycle import move_to_bin

    ctx, grant, target = current_run_context.get(), current_tool_grant.get(), current_recycle_target.get()
    if (not ctx or not ctx.interactive or not grant or grant[0] != ctx.root_run_id
            or grant[2:] != ("recycle_file", args_digest({"path": path}))
            or not target or ctx.recycle_attempts):
        return ToolResult("denied", "缺少本次文件的有效确认，未操作。")
    cancelled = current_request_cancel.get() or (lambda: False)
    from app.agents.prompting.intent import current_user_text
    try:
        unchanged = requested_target(path, current_user_text.get()) == target and target.matches()
    except ValueError:
        unchanged = False
    if cancelled() or not unchanged:
        return ToolResult("denied", "请求已取消或文件已变化，未操作。")
    ctx.recycle_attempts.add(grant[1])
    try:
        if move_to_bin(target.path, lambda: not cancelled() and target.matches()):
            return ToolResult("ok", f"已将「{target.path.name}」移入回收站，可在回收站还原。")
    except Exception:
        pass  # Shell 出错时可能已操作，必须检查目标，不能自动重放。
    if target.matches():
        return ToolResult("error", "未能移入回收站，文件仍在原处。")
    return ToolResult("unknown", "未能核实回收结果，请检查原位置和回收站，不要重复操作。")


def register(reg):
    reg.register(Tool("recycle_file", "用户明确删除单个本地普通文件时传绝对路径。明确说出桌面文件名时，"
                      "直接传原文文件名（可不带扩展名），无需列出桌面。工具会在本机核对唯一匹配。"
                      "逐次确认后仅移入回收站。禁止使用脚本代替，未核实不重试。",
                      {"type": "object", "required": ["path"], "additionalProperties": False,
                       "properties": {"path": {"type": "string", "minLength": 1}}}, recycle_file))
