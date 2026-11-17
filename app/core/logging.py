"""桌宠和后台服务共用的日志入口；重复初始化不会叠加输出。"""
from __future__ import annotations

import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path


class ConsoleFormatter(logging.Formatter):
    def __init__(self, service: str, *, color: bool = False):
        super().__init__(f"%(asctime)s | %(levelname)-7s | {service} | %(name)s | %(message)s", "%H:%M:%S")
        self.color = color

    def format(self, record):
        line = super().format(record)
        if self.color:
            shade = {logging.DEBUG: 90, logging.INFO: 36, logging.WARNING: 33,
                     logging.ERROR: 31, logging.CRITICAL: 35}.get(record.levelno, 0)
            return f"\033[{shade}m{line}\033[0m"
        return line


def configure_logging(root: Path, service: str = "pet", level: str = "INFO") -> None:
    logger = logging.getLogger()
    severity = getattr(logging, str(level).upper(), logging.INFO)
    logger.setLevel(severity)
    for handler in list(logger.handlers):
        if getattr(handler, "_desktop_pet", False):
            logger.removeHandler(handler)
            handler.close()
    stream = sys.stderr
    console = logging.StreamHandler(stream)
    console.setFormatter(ConsoleFormatter(service, color=bool(stream and stream.isatty())))
    handlers = [console]
    try:
        folder = Path(root) / "logs"
        folder.mkdir(parents=True, exist_ok=True)
        file = RotatingFileHandler(folder / f"{service}.log", maxBytes=2_000_000,
                                   backupCount=3, encoding="utf-8")
        file.setFormatter(logging.Formatter(
            f"%(asctime)s | %(levelname)-7s | {service} | %(name)s | %(message)s"))
        handlers.append(file)
    except OSError:
        logger.warning("日志文件不可写，继续输出到控制台", exc_info=True)
    for handler in handlers:
        handler._desktop_pet = True
        logger.addHandler(handler)
    for name in ("urllib3", "httpx", "httpcore", "asyncio", "websockets", "uvicorn.access"):
        logging.getLogger(name).setLevel(logging.WARNING)
