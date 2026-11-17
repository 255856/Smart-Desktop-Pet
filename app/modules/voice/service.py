"""跨进程读取语音服务总开关。"""
from __future__ import annotations

from app.core.paths import app_root
import json
from functools import lru_cache
from pathlib import Path

import yaml


@lru_cache(maxsize=8)
def _read_enabled(path: str, modified: int, size: int, default: bool) -> bool:
    try:
        source = Path(path)
        if source.suffix == ".yaml":
            data = yaml.safe_load(source.read_text("utf-8")) or {}
            value = (data.get("character") or {}).get("voice_service_enabled", default)
        else:
            value = json.loads(source.read_text("utf-8")).get("voice_service_enabled", default)
        return value if isinstance(value, bool) else default
    except (OSError, ValueError, AttributeError, yaml.YAMLError):
        return default


def voice_service_enabled(root: Path | None = None, *, default: bool = True) -> bool:
    root = root or app_root()
    for name in ("config.yaml", "settings.json"):
        path = root / name
        try:
            stat = path.stat()
        except OSError:
            continue
        default = _read_enabled(str(path.resolve()), stat.st_mtime_ns, stat.st_size, default)
    return default
