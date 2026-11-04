"""收件箱与声音页共用的任务读取。"""
from __future__ import annotations

import json
import logging
import re
import threading
from pathlib import Path


class VoiceJobs:
    def __init__(self, data_dir: Path, project_root: Path, notifications):
        self.data_dir = data_dir
        self.root = project_root
        self.notifications = notifications
        self._seen = {}
        self._stop = threading.Event()
        self._worker = None
        self._lock = threading.Lock()

    def start(self):
        if self._worker and self._worker.is_alive():
            return
        self._stop.clear()

        def watch():
            while not self._stop.is_set():
                try:
                    self.list()
                except Exception:
                    logging.getLogger(__name__).exception("语音任务通知同步失败")
                self._stop.wait(1)

        self._worker = threading.Thread(target=watch, daemon=True, name="voice-notifications")
        self._worker.start()

    def stop(self):
        self._stop.set()
        if self._worker:
            self._worker.join(timeout=2)

    def output_dir(self):
        import yaml
        try:
            config = yaml.safe_load((self.root / "app" / "core" / "companion_config.yaml").read_text("utf-8")) or {}
            directory = str((config.get("voice") or {}).get("output_dir") or "data/voice_out")
        except (OSError, ValueError, yaml.YAMLError, AttributeError):
            directory = "data/voice_out"
        path = Path(directory).expanduser()
        if not path.is_absolute() and path.parts and path.parts[0] == "data":
            return self.data_dir.joinpath(*path.parts[1:]).resolve()
        return (self.root / path).resolve()

    def path(self, job_id):
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,160}", job_id):
            raise ValueError("无效的任务号")
        return self.output_dir() / (job_id + ".voicejob.json")

    def get(self, job_id, *, directory=None):
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,160}", job_id):
            raise ValueError("无效的任务号")
        path = (directory or self.output_dir()) / (job_id + ".voicejob.json")
        try:
            if not path.is_file() or path.stat().st_size > 1024 * 1024:
                return None
            item = json.loads(path.read_text("utf-8"))
            if not isinstance(item, dict):
                return None
            item["id"] = job_id
            return item
        except (OSError, ValueError):
            return None

    def list(self):
        with self._lock:
            return self._scan()

    def _scan(self):
        directory = self.output_dir()
        try:
            paths = sorted(directory.glob("*.voicejob.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:100]
        except OSError:
            return []
        items = []
        for path in paths:
            job_id = path.name.removesuffix(".voicejob.json")
            try:
                item = self.get(job_id, directory=directory)
            except ValueError:
                continue
            if item is None:
                continue
            items.append(item)
            state = item.get("state")
            signature = (state, item.get("error"), item.get("path"))
            if state in {"done", "failed", "cancelled"} and self._seen.get(job_id) != signature:
                label = {"done": "合成完成", "failed": "合成失败", "cancelled": "合成已取消"}[state]
                body = str(item.get("text") or "语音任务")[:400]
                if item.get("error"):
                    body += "\n" + str(item["error"])[:2000]
                self.notifications.publish(label, body, category="task", source="声音",
                                           target="voice", key="voice:"+job_id,
                                           metadata={"job_id": job_id, "state": state})
                self._seen[job_id] = signature
        return items

    @staticmethod
    def public(item):
        keys = ("id", "state", "kind", "text", "note", "created", "updated", "error", "stage", "queued", "duration")
        return {**{key: item.get(key) for key in keys}, "retryable": bool(item.get("retry_args")),
                "has_audio": item.get("state") == "done" and bool(item.get("path"))}
