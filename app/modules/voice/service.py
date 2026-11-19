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


def voice_character(root: Path | None = None):
    """独立进程读取与桌面一致的音色配置，不导入 Qt，也不启动模型。"""
    from app.core.configuration.config import add_local_voice_profiles, load_config
    from app.core.configuration.pet_settings import SETTING_SCHEMA
    from app.core.configuration.settings_store import SettingsStore

    root = root or app_root()
    cfg = load_config(root / "config.yaml")
    character = cfg.character
    store = SettingsStore(root / "settings.json")
    for key, spec in SETTING_SCHEMA.items():
        if spec["group"] == "语音":
            value = store.get(key, None)
            if value is not None:
                setattr(character, key, value)
    add_local_voice_profiles(character, root)
    if character.tts_engine == "minimax" and not character.minimax_api_key:
        character.minimax_api_key = cfg.llm.api_key
    return character
