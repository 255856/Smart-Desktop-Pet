"""设置持久化：把用户设置保存到 JSON 文件。

原子写（临时文件 + fsync + os.replace + .bak.json 备份），
避免中途崩溃导致文件损坏。与 SaveStore.write_sync 同一套模式。
"""
import json
import logging
import os
import shutil
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from app.core.persistence.recovery import replace_file

log = logging.getLogger(__name__)

#: 连续快速写窗口（秒）—— 1 秒内多次写跳过重复备份，始终 fsync。
_RAPID_WRITE_WINDOW_S = 1.0
_PATH_LOCKS: dict[str, Any] = {}
_PATH_LOCKS_GUARD = threading.Lock()

OBSOLETE_SETTINGS = frozenset({"renderer", "frame_ms", "lock_first_idle",
    "motion_idle_s", "motion_walk_s", "motion_decide_s", "crossfade_ms",
    "agent_backend", "brain_backend", "crossfade_enabled", "random_sticker_enabled",
    "sticker_size", "sticker_rotation", "sticker_min_s", "sticker_max_s", "sticker_duration_s"})


def migrate_settings(data):
    return {key: value for key, value in data.items() if key not in OBSOLETE_SETTINGS}


class SettingsStore:
    """轻量 JSON 键值存储，用于持久化用户设置。"""

    def __init__(self, path: str | Path = "settings.json"):
        self.path = Path(path).resolve()
        self._data: dict[str, Any] = {}
        with _PATH_LOCKS_GUARD:
            self._lock = _PATH_LOCKS.setdefault(os.path.normcase(str(self.path)), threading.RLock())
        self._last_write_ts: float = 0.0
        self.recovery_warning = ""
        self._load()

    def _load(self):
        with self._lock:
            if self.path.is_file():
                try:
                    data = json.loads(self.path.read_text("utf-8"))
                    if not isinstance(data, dict):
                        raise ValueError("设置文件根节点必须是对象")
                    self._data = migrate_settings(data)
                except Exception as e:  # noqa: BLE001
                    log.warning("设置加载失败：%s", e)
                    backup = self.path.with_suffix(".bak.json")
                    try:
                        data = json.loads(backup.read_text("utf-8"))
                        if isinstance(data, dict):
                            self._data = migrate_settings(data)
                    except (OSError, ValueError):
                        pass
                    self.recovery_warning = "设置文件损坏，已读取备份或默认设置；原文件已保留"

    def _save(self):
        """原子写：先写临时文件 + fsync，再 os.replace。

        同时把上一份 copy 到 .bak.json 备份。
        """
        text = json.dumps(self._data, ensure_ascii=False, indent=2)
        self.path.parent.mkdir(parents=True, exist_ok=True)

        # 连续快速写只跳过重复备份。
        rapid = bool(
            self._last_write_ts
            and (time.time() - self._last_write_ts) < _RAPID_WRITE_WINDOW_S
        )

        # 备份旧文件（如果存在）
        if self.recovery_warning and self.path.is_file():
            preserved = self.path.with_name(self.path.name + f".corrupt-{time.time_ns()}")
            shutil.copy2(self.path, preserved)
        elif not rapid and self.path.is_file():
            try:
                shutil.copy2(self.path, self.path.with_suffix(".bak.json"))
            except Exception as e:  # noqa: BLE001
                log.warning("备份设置失败：%s", e)

        # 临时文件 + 原子替换
        fd, tmp = tempfile.mkstemp(
            prefix=".settings-", suffix=".json", dir=str(self.path.parent)
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(text)
                f.flush()
                os.fsync(f.fileno())
            replace_file(tmp, self.path)
            self._last_write_ts = time.time()
        except Exception:  # noqa: BLE001
            try:
                os.unlink(tmp)
            except OSError:
                pass
            log.warning("设置保存失败", exc_info=True)
            raise

    def get(self, key: str, default: Any = None) -> Any:
        """获取设置值，不存在时返回 default。"""
        with self._lock:
            return self._data.get(key, default)

    def set(self, key: str, value: Any) -> None:
        """设置值并立即落盘。"""
        self.set_many({key: value})

    def set_many(self, values: dict[str, Any]) -> None:
        """持锁批量更新；落盘成功后生效，失败恢复旧值并上报。"""
        if not values:
            return
        with self._lock:
            # 多实例写入时合并磁盘最新值，避免旧缓存覆盖其它设置。
            self._load()
            previous = self._data
            self._data = {**previous, **values}
            if self._data == previous and self.path.is_file() and not self.recovery_warning:
                return
            try:
                self._save()
            except Exception:
                self._data = previous
                raise
