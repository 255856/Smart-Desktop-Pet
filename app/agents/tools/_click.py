"""有次数、时长上限且可立即取消的窗口定点左键。"""
from __future__ import annotations

import sys
import threading
import time

from app.agents.runtime.events import args_digest, current_run_context, current_tool_grant
from app.core.execution_context import current_request_cancel

from ._core import Tool, ToolResult

_BUSY = threading.Lock()


def click_loop(device, count, interval_ms, cancelled, *, clock=time.monotonic, sleep=time.sleep):
    done = 0
    target = None
    deadline = clock() + 15
    next_at = 0

    def stopped(reason):
        return ToolResult("error", f"{reason}。已向目标窗口发送 {done}/{count} 次点击，已停止。",
                          error_code="click_stopped")

    while done < count:
        command = device.command()
        if cancelled() or command == "stop":
            return stopped("已取消")
        now = clock()
        if now >= deadline:
            return stopped("等待 F8 超时" if target is None else "达到运行时限")
        if target is None:
            if command != "start":
                sleep(.02)
                continue
            target = device.target()
            if target is None:
                return stopped("请选择其他应用的前台窗口内容区，并松开鼠标和组合键")
            deadline = now + 20
        if device.target() != target:
            return stopped("鼠标位置、按键或目标窗口已改变")
        if now < next_at:
            sleep(min(next_at - now, .02))
            continue
        if cancelled() or device.command() == "stop":
            return stopped("已取消")
        if not device.click(target):
            return stopped("窗口未响应或目标已变化，最后一次点击无法确认")
        done += 1
        next_at = clock() + interval_ms / 1000
    return ToolResult("ok", f"已向选定窗口发送 {done} 次左键点击，未核实应用内效果。")


def click_mouse(**args):
    ctx, grant = current_run_context.get(), current_tool_grant.get()
    if not ctx or not ctx.interactive or not grant or grant[0] != ctx.root_run_id or (
            grant[2:] != ("click_mouse", args_digest(args))):
        return ToolResult("denied", "没有本次点击的确认。", error_code="missing_grant")
    count, interval = args.get("count", 1), args.get("interval_ms", 500)
    if type(count) is not int or type(interval) is not int or not (
            1 <= count <= 100 and 100 <= interval <= 5000 and (count - 1) * interval <= 18000):
        return ToolResult("error", "请使用 1 至 100 次、间隔 100 至 5000 毫秒、总间隔不超过 18 秒的点击。")
    if sys.platform != "win32":
        return ToolResult("error", "目前仅支持 Windows。")
    if not _BUSY.acquire(blocking=False):
        return ToolResult("denied", "已经有一组点击在等待或执行，请用 Esc 停止。")
    try:
        from app.infra.windows_click import WindowsClick
        with WindowsClick() as device:
            return click_loop(device, count, interval, current_request_cancel.get() or (lambda: False))
    except OSError as exc:
        return ToolResult("error", str(exc), error_code="click_unavailable")
    finally:
        _BUSY.release()


def register(reg):
    reg.register(Tool("click_mouse",
        "用户要求在前台窗口定点单击或连点时调用。确认后15秒内由用户移到目标按F8开始，Esc停止。总间隔≤18秒。不可用于敏感操作。",
        {"type": "object", "additionalProperties": False, "required": ["count"],
         "properties": {
             "count": {"type": "integer", "minimum": 1, "maximum": 100, "description": "左键点击次数"},
             "interval_ms": {"type": "integer", "minimum": 100, "maximum": 5000, "description": "间隔毫秒，默认500"},
         }}, click_mouse))
