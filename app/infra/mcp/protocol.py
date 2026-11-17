"""MCP（Model Context Protocol）stdio JSON-RPC 客户端。"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import queue
import shutil
import subprocess
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

log = logging.getLogger(__name__)


#  MCP 协议常量

PROTOCOL_VERSION = "2024-11-05"
CLIENT_NAME = "desktop-pet"
CLIENT_VERSION = "3.0.0"


@dataclass
class MCPServerConfig:
    """单个 MCP server 的启动配置。"""
    name: str
    command: str                       # 可执行文件路径
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    cwd: Optional[str] = None
    description: str = ""
    enabled: bool = True
    #: 单次 tools/call 的墙钟超时（秒）。默认 30 —— 大多数 MCP 工具都是毫秒级。
    #: 需要跑模型推理的 server（比如本项目的 voice server 要跑 RVC 转换，
    #: 单次 ~30 秒）要调大，否则客户端先超时、工具其实还在跑。
    call_timeout: float = 30.0
    #: False → 这个 server 的工具**不原生下发给模型**，只经网关调用
    #:（playwright 的 25 个工具 schema ≈ 9.5k token → 走 browser 网关按需取）。
    expose: bool = True


@dataclass
class MCPTool:
    """从 MCP server 拿到的工具定义。"""
    name: str
    description: str
    parameters: dict                  # JSON Schema
    server: str                       # 来自哪个 server
    dangerous: bool = False


#  stdio JSON-RPC 客户端


class MCPStdioClient:
    """一个 stdio JSON-RPC 客户端，连接一个 MCP server 子进程。"""

    def __init__(self, config: MCPServerConfig):
        self.config = config
        self.proc: Optional[subprocess.Popen] = None
        self._next_id = 1
        self._lock = asyncio.Lock()
        self._initialized = False
        self._tools: list[dict] = []
        self._responses: dict[int, queue.Queue] = {}

    def _popen_argv(self) -> list[str]:
        """拼 Popen 的 argv —— Windows 上 .cmd/.bat **不能直接 exec**。

        npx / npm 在 Windows 上是 .cmd（shutil.which 返回 npx.CMD），
        直接 Popen(["npx", ...]) 会 WinError 2（系统找不到指定的文件）。
        这种要走 cmd /c。
        未限定路径的 Python 使用当前运行环境，避免 PATH 选中其他 Python。
        """
        cmd = self.config.command
        args = list(self.config.args)
        if (cmd.lower() in {"python", "python.exe", "python3", "python3.exe"}
                and not getattr(sys, "frozen", False)):
            return [sys.executable, *args]
        if os.name == "nt":
            found = shutil.which(cmd) or cmd
            if found.lower().endswith((".cmd", ".bat")):
                comspec = os.environ.get("COMSPEC") or "cmd.exe"
                # cmd /c 的坑：路径带空格（C:\Program Files\…）时它会把引号
                # 吃掉再按空格拆词 → "C:\Program 不是内部或外部命令"。
                # 用 call 这个**内置命令**：它按规矩处理引号（实测可行）。
                return [comspec, "/c", "call", found, *args]
            if os.path.isabs(found):
                return [found, *args]
        return [cmd, *args]

    async def start(self) -> None:
        """启动子进程。"""
        if self.proc is not None and self.proc.poll() is None:
            return
        env = os.environ.copy()
        env.update(self.config.env)
        try:
            self.proc = subprocess.Popen(
                self._popen_argv(),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                cwd=self.config.cwd,
                text=True,
                # MCP stdio 传输规定为 UTF-8。text=True 只默认取
                # locale.getpreferredencoding()，Windows CI runner 上是 cp1252
                # （charmap），子进程写中文 JSON 会 UnicodeEncodeError，
                # 表现为 tools/list 拿不到任何工具。
                encoding="utf-8",
                errors="replace",
                bufsize=1,           # 行缓冲
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except FileNotFoundError as e:
            raise RuntimeError(f"MCP server {self.config.name} 启动失败：{e}")
        log.info("MCP server '%s' 已启动 (pid=%d)",
                 self.config.name, self.proc.pid)
        proc = self.proc

        def read_stdout():
            for line in (getattr(proc, "stdout", None) or ()):
                try:
                    message = json.loads(line)
                    response = self._responses.get(message.get("id"))
                    if response is not None:
                        response.put(message)
                except (ValueError, AttributeError, TypeError):
                    continue

        def drain_stderr():
            for _line in (getattr(proc, "stderr", None) or ()):
                pass

        threading.Thread(target=read_stdout, daemon=True).start()
        threading.Thread(target=drain_stderr, daemon=True).start()
        await self._initialize()

    async def stop(self) -> None:
        if self.proc is None:
            return
        try:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        except Exception:  # noqa: BLE001
            pass
        self.proc = None
        for response in list(self._responses.values()):
            response.put({"error": {"message": "MCP 服务已停止"}})
        self._initialized = False
        log.info("MCP server '%s' 已停止", self.config.name)

    async def _send(self, method: str, params: dict | None = None,
                    timeout: float = 30.0) -> dict:
        """发送 JSON-RPC 请求，等待响应。"""
        if self.proc is None:
            raise RuntimeError(f"MCP {self.config.name} 未启动")
        async with self._lock:
            req_id = self._next_id
            self._next_id += 1
            self._responses[req_id] = queue.Queue()
            msg = {"jsonrpc": "2.0", "id": req_id, "method": method}
            if params is not None:
                msg["params"] = params
            line = json.dumps(msg, ensure_ascii=False)
            try:
                self.proc.stdin.write(line + "\n")
                self.proc.stdin.flush()
            except Exception as e:  # noqa: BLE001
                self._responses.pop(req_id, None)
                raise RuntimeError(f"MCP {self.config.name} 写失败：{e}")
            from app.core.file_scan import cancel_check
            check = cancel_check.get()
            response_queue = self._responses[req_id]
            task = asyncio.create_task(asyncio.to_thread(self._read_response, req_id, timeout, response_queue))

            def notify_cancel():
                notification = {"jsonrpc": "2.0", "method": "notifications/cancelled",
                                "params": {"requestId": req_id, "reason": "用户取消"}}
                try:
                    self.proc.stdin.write(json.dumps(notification) + "\n")
                    self.proc.stdin.flush()
                except (OSError, AttributeError):
                    pass

            try:
                while not task.done():
                    if method == "tools/call" and check and check():
                        notify_cancel()
                        raise asyncio.CancelledError()
                    await asyncio.wait({task}, timeout=0.1)
                return task.result()
            except (asyncio.CancelledError, TimeoutError):
                notify_cancel()
                def consume(completed):
                    if not completed.cancelled():
                        completed.exception()
                task.add_done_callback(consume)
                raise
            finally:
                self._responses.pop(req_id, None)
                if not task.done():
                    response_queue.put({"error": {"message": "请求已取消"}})

    def _read_response(self, req_id: int, timeout: float, responses=None) -> dict:
        """同步读一行响应（必须在 to_thread 里跑）。"""
        import time
        deadline = time.monotonic() + timeout
        responses = responses if responses is not None else self._responses[req_id]
        while time.monotonic() < deadline:
            try:
                msg = responses.get(timeout=min(0.1, max(0.001, deadline - time.monotonic())))
            except queue.Empty:
                if self.proc is None or self.proc.poll() is not None:
                    raise RuntimeError(f"MCP {self.config.name} 进程退出")
                continue
            if "error" in msg:
                err = msg["error"]
                raise RuntimeError(f"MCP {self.config.name} 错误：{err.get('message')} (code={err.get('code')})")
            return msg.get("result", {})
        raise TimeoutError(f"MCP {self.config.name} 请求超时")

    async def _initialize(self) -> None:
        """握手。"""
        result = await self._send("initialize", {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": CLIENT_NAME, "version": CLIENT_VERSION},
        })
        log.info("MCP %s initialized: %s", self.config.name,
                 result.get("serverInfo", {}).get("name", "?"))
        # 通知 initialized
        try:
            self.proc.stdin.write(json.dumps({
                "jsonrpc": "2.0", "method": "notifications/initialized"
            }) + "\n")
            self.proc.stdin.flush()
        except Exception:  # noqa: BLE001
            pass
        self._initialized = True

    async def list_tools(self) -> list[dict]:
        """获取 server 注册的工具列表。"""
        if not self._initialized:
            return []
        result = await self._send("tools/list", {})
        tools = result.get("tools", [])
        self._tools = tools
        return tools

    async def call_tool(self, name: str, arguments: dict,
                        timeout: float = 30.0) -> str:
        """调用一个 MCP 工具，返回文本结果。"""
        if not self._initialized:
            raise RuntimeError(f"MCP {self.config.name} 未初始化")
        result = await self._send(
            "tools/call",
            {"name": name, "arguments": arguments},
            timeout=timeout,
        )
        # MCP 工具返回 content 列表（多个 text/image 块）
        content = result.get("content") or []
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(item.get("text", ""))
            elif isinstance(item, dict):
                parts.append(json.dumps(item, ensure_ascii=False))
        text = "\n".join(parts) if parts else "（无返回内容）"
        if result.get("isError") and not text.startswith("失败："):
            return "失败：" + text
        return text

    @property
    def is_alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None


#  MCPClientRegistry：管理多个 MCP server 客户端


class MCPClientRegistry:
    """MCP server 集合 + 工具桥接到 ToolRegistry。

    所有 async 操作走一个**常驻后台事件循环**（_ensure_loop 启动的守护线程）。
    原因：MCPStdioClient 的 asyncio.Lock / 子进程 IO 都绑定创建时的 loop；
    若 start_all 与 call_tool 各自 asyncio.run 起新 loop，锁会跨 loop 使用
    （Python 3.10+ 直接 RuntimeError）。统一 run_coroutine_threadsafe 到同一
    loop 彻底规避，工具调用侧也能从任意线程安全发起。
    """

    def __init__(self):
        self._configs: dict[str, MCPServerConfig] = {}
        self._clients: dict[str, MCPStdioClient] = {}
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._loop_thread: Optional[threading.Thread] = None

    def _ensure_loop(self) -> asyncio.AbstractEventLoop:
        if self._loop is None or self._loop.is_closed():
            self._loop = asyncio.new_event_loop()
            asyncio.set_event_loop(self._loop)
            self._loop_thread = threading.Thread(
                target=self._loop.run_forever, daemon=True, name="mcp-loop")
            self._loop_thread.start()
        return self._loop

    def run_sync(self, coro, timeout: float = 30.0):
        """在常驻 loop 上跑一个协程并阻塞等结果（线程安全）。"""
        loop = self._ensure_loop()
        future = asyncio.run_coroutine_threadsafe(coro, loop)
        return future.result(timeout=timeout)

    def load_from_yaml(self, path: str | Path) -> int:
        """从 yaml 加载 server 配置。返回加载数量。"""
        p = Path(path)
        if not p.is_file():
            return 0
        try:
            import yaml
            data = yaml.safe_load(p.read_text("utf-8")) or {}
        except Exception as e:  # noqa: BLE001
            log.warning("加载 MCP 配置失败：%s", e)
            return 0
        servers = data.get("servers", []) or []
        for s in servers:
            if not s.get("enabled", True):
                continue
            cfg = MCPServerConfig(
                name=s["name"],
                command=s["command"],
            expose=bool(s.get("expose", True)),
                args=s.get("args", []) or [],
                env=s.get("env", {}) or {},
                cwd=s.get("cwd"),
                description=s.get("description", ""),
                call_timeout=float(s.get("call_timeout", 30.0) or 30.0),
            )
            self._configs[cfg.name] = cfg
        return len(self._configs)

    def register(self, config: MCPServerConfig) -> None:
        self._configs[config.name] = config

    async def start_all(self) -> dict[str, list[dict]]:
        """启动所有 server，返回 {server_name: [tools]}。"""
        results: dict[str, list[dict]] = {}
        for name, cfg in self._configs.items():
            client = MCPStdioClient(cfg)
            try:
                await client.start()
                tools = await client.list_tools()
                self._clients[name] = client
                results[name] = tools
            except Exception as e:  # noqa: BLE001
                log.warning("MCP %s 启动失败：%s", name, e)
                results[name] = []
        return results

    async def stop_all(self) -> None:
        for client in self._clients.values():
            try:
                await client.stop()
            except Exception:  # noqa: BLE001
                pass
        self._clients.clear()

    def get_client(self, name: str) -> Optional[MCPStdioClient]:
        return self._clients.get(name)

    async def call(self, server: str, tool: str,
                   arguments: dict, timeout: float = 30.0) -> str:
        """调一个 server 的一个 tool。"""
        client = self._clients.get(server)
        if client is None:
            raise RuntimeError(f"MCP server '{server}' 未启动")
        return await client.call_tool(tool, arguments, timeout=timeout)

    # -------------------------------------------------- 同步封装（UI / 工具侧用）
    def start_all_sync(self, timeout: float = 20.0) -> dict[str, list[dict]]:
        """启动所有 server（阻塞；内部走常驻 loop）。"""
        return self.run_sync(self.start_all(), timeout=timeout)

    def stop_all_sync(self, timeout: float = 10.0) -> None:
        """停止所有 server 并关闭常驻 loop（阻塞；进程退出前调用）。"""
        try:
            self.run_sync(self.stop_all(), timeout=timeout)
        except Exception:  # noqa: BLE001
            log.debug("MCP stop_all 异常（忽略）", exc_info=True)
        if self._loop is not None and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._loop.stop)
        if self._loop_thread is not None:
            self._loop_thread.join(timeout=3)
        self._loop = None
        self._loop_thread = None

    def all_tools(self) -> list[MCPTool]:
        """返回所有 server 注册的工具（启动后才有）。"""
        out: list[MCPTool] = []
        for server_name, client in self._clients.items():
            for t in client._tools:  # noqa: SLF001
                out.append(MCPTool(
                    name=t.get("name", "?"),
                    description=t.get("description", ""),
                    parameters=t.get("inputSchema", {"type": "object",
                                                     "properties": {}}),
                    server=server_name,
                    dangerous=bool(t.get("dangerous", False)),
                ))
        return out

    def call_timeout_of(self, server_name: str) -> float:
        """某个 server 的工具调用超时（秒）；没配就用默认 30。"""
        cfg = self._configs.get(server_name)
        try:
            return float(getattr(cfg, "call_timeout", 30.0) or 30.0)
        except (TypeError, ValueError):
            return 30.0

    def bridge_to(self, registry, dangerous_tools: Optional[set[str]] = None) -> int:
        """把 MCP tools 注册到本地 ToolRegistry，返回注册数量。

        每个 MCP tool 在本地对应一个同步包装函数：所有调用统一 run_sync
        到常驻 loop（与 start_all 同一 loop，避免 asyncio.Lock 跨 loop）。
        """
        from app.agents.tools import Tool
        dangerous_tools = dangerous_tools or {"open_app", "open_website"}
        bridged = 0
        for mcp_tool in self.all_tools():
            if not mcp_tool.name:
                continue
            # 命名空间：mcp_<server>_<tool>
            local_name = f"mcp_{mcp_tool.server}_{mcp_tool.name}"
            server_name = mcp_tool.server
            tool_name = mcp_tool.name
            is_dangerous = mcp_tool.dangerous or (
                local_name in dangerous_tools)
            # 该 server 自己的工具调用超时（跑推理的 server 要调大）
            tool_timeout = self.call_timeout_of(mcp_tool.server)

            def make_fn(s=server_name, t=tool_name, to=tool_timeout):
                def fn(**kwargs) -> str:
                    try:
                        return self.run_sync(
                            self.call(s, t, kwargs, timeout=to),
                            timeout=to + 15)
                    except Exception as e:  # noqa: BLE001
                        return f"错误：MCP 调用失败：{e}"
                return fn

            registry.register(Tool(
                name=local_name,
                description=f"[MCP/{mcp_tool.server}] {mcp_tool.description}",
                parameters=mcp_tool.parameters,
                fn=make_fn(),
                # expose: false → 只经网关调用，不原生下发给模型
                gateway_only=not getattr(self._configs.get(server_name),
                                       "expose", True),
            ))
            bridged += 1
        return bridged


async def _await_coro(coro):
    """只是 await 一下用于在线程里跑。"""
    return await coro
