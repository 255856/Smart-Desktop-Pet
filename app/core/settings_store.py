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

log = logging.getLogger(__name__)

#: 连续快速写窗口（秒）—— 1 秒内多次写算连续，跳过 fsync 和 .bak 备份
_RAPID_WRITE_WINDOW_S = 1.0


class SettingsStore:
    """轻量 JSON 键值存储，用于持久化用户设置。"""

    def __init__(self, path: str | Path = "settings.json"):
        self.path = Path(path)
        self._data: dict[str, Any] = {}
        self._lock = threading.Lock()
        self._last_write_ts: float = 0.0
        self._load()

    def _load(self):
        with self._lock:
            if self.path.is_file():
                try:
                    self._data = json.loads(self.path.read_text("utf-8"))
                except Exception as e:  # noqa: BLE001
                    log.warning("设置加载失败：%s", e)

    def _save(self):
        """原子写：先写临时文件 + fsync，再 os.replace。

        同时把上一份 copy 到 .bak.json 备份。
        """
        text = json.dumps(self._data, ensure_ascii=False, indent=2)

        # 连续快速写 → 轻量路径（跳过 fsync + bak 备份）
        rapid = bool(
            self._last_write_ts
            and (time.time() - self._last_write_ts) < _RAPID_WRITE_WINDOW_S
        )

        # 备份旧文件（如果存在）
        if not rapid and self.path.is_file():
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
                if not rapid:
                    try:
                        os.fsync(f.fileno())
                    except (OSError, ValueError, KeyError, TypeError) as e:
                        log.debug("ignored: %s", e)
            os.replace(tmp, self.path)
            self._last_write_ts = time.time()
        except Exception:  # noqa: BLE001
            try:
                os.unlink(tmp)
            except OSError:
                pass
            log.warning("设置保存失败", exc_info=True)

    def get(self, key: str, default: Any = None) -> Any:
        """获取设置值，不存在时返回 default。"""
        with self._lock:
            return self._data.get(key, default)

    def set(self, key: str, value: Any) -> None:
        """设置值并立即落盘。"""
        with self._lock:
            self._data[key] = value
            self._save()

    def set_many(self, values: dict[str, Any]) -> None:
        """批量设置 + **只落盘一次**。

        设置面板一次改动往往涉及多个键（模型配置就是 7 个）。逐个 set()
        会把整份 JSON 序列化重写 N 遍——输 40 字符 API key 就是 280 次
        整文件写（实测把面板卡得打字都跟不上）。
        """
        if not values:
            return
        with self._lock:
            self._data.update(values)
            self._save()
