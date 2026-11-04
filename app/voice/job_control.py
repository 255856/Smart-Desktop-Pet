"""Cancellation requests shared by the UI and the voice subprocess."""
from pathlib import Path
import re


def cancel_path(job_path: Path) -> Path:
    return job_path.with_name(job_path.name + ".cancel")


def request_cancel(job_path: Path) -> None:
    if not re.fullmatch(r"[A-Za-z0-9_-]+\.voicejob\.json", job_path.name):
        raise ValueError("无效的语音任务号")
    if not job_path.is_file():
        raise FileNotFoundError("语音任务不存在")
    cancel_path(job_path).touch(exist_ok=True)
