"""语音识别（ASR）模块：麦克风录音 + faster-whisper 转文字。"""
from __future__ import annotations

from contextlib import contextmanager
import logging
import os
import threading
from typing import Optional

import numpy as np

from app.core.qt.qt_compat import QObject, Signal

log = logging.getLogger(__name__)

# 必须在 import torch / faster_whisper / ctranslate2 之前设
os.environ.setdefault("OMP_NUM_THREADS", "1")
os.environ.setdefault("KMP_DUPLICATE_LIB_OK", "TRUE")
os.environ.setdefault("KMP_WARNINGS", "0")
os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
os.environ.setdefault("HF_HUB_DISABLE_SSL_VERIFICATION", "1")


_mic_lock = threading.Lock()


@contextmanager
def microphone(blocksize):
    """按键优先。监听线程退出当前音频块之后才交出设备。"""
    import sounddevice as sd
    if not _mic_lock.acquire(timeout=1):
        raise RuntimeError("麦克风正忙，请重试。")
    try:
        with sd.InputStream(samplerate=16000, channels=1,
                            dtype="float32", blocksize=blocksize) as stream:
            yield stream
    finally:
        _mic_lock.release()


def asr_available() -> bool:
    """sounddevice / faster-whisper 是否已安装（UI 降级判断）。

    用 find_spec 只查存在性、不执行模块——faster_whisper 的 import 会连带
    加载 ctranslate2 等重组件，在聊天窗口构造时执行会把 UI 卡住一两秒。
    """
    from importlib.util import find_spec
    try:
        return (find_spec("sounddevice") is not None
                and find_spec("faster_whisper") is not None)
    except Exception:  # noqa: BLE001
        return False


class SpeechRecognizer(QObject):
    """按住说话 → 语音转文字。

    用法：
        r = SpeechRecognizer(model_size="base", language="zh")
        r.recording_started.connect(...)     # 开始采音（UI 可显示「录音中」）
        r.text_ready.connect(on_text)        # 识别完成回掉，参数是文本
        r.error.connect(on_err)              # 识别失败回掉，参数是错误信息
        r.start_recording()
        r.stop_and_recognize()
    """

    recording_started = Signal()
    recording_finished = Signal()
    text_ready = Signal(str)
    error = Signal(str)
    model_loaded = Signal(object)   # WhisperModel 实例就绪后 emit 一次（wake_word 等可订阅）

    SAMPLE_RATE = 16000          # whisper 标准采样率
    _result = Signal(int, str, str)
    _AVERAGE_MAX_SECONDS = 30.0  # 单次最长录音（超过自动截断）

    def __init__(self, model_size: str = "base", language: str = "zh"):
        super().__init__()
        self.model_size = model_size
        self.language = language

        self._recorder_thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._generation = 0
        self._result.connect(self._deliver)

        # 模型惰性加载（独立线程），只 load 一次
        self._model = None
        self._model_lock = threading.Lock()
        self.service_enabled_fn = None

    def _service_enabled(self) -> bool:
        if self.service_enabled_fn is not None:
            return self.service_enabled_fn()
        from app.modules.voice.service import voice_service_enabled
        return voice_service_enabled()

    def cancel_recording(self) -> None:
        self._generation += 1
        self._stop_event.set()

    def _deliver(self, generation, status, text):
        # 模型运行中不能强制中断，切换服务或用户取消后丢弃旧结果。
        if generation != self._generation or not self._service_enabled():
            return
        if status == "recorded":
            self.recording_finished.emit()
        elif status == "error":
            self.error.emit(text)
        else:
            self.text_ready.emit(text)

    def start_recording(self) -> None:
        if not self._service_enabled():
            return
        self.cancel_recording()
        self._stop_event = threading.Event()
        self._recorder_thread = threading.Thread(
            target=self._record_loop, args=(self._generation, self._stop_event),
            daemon=True, name="asr-record")
        self._recorder_thread.start()
        self.recording_started.emit()

    def stop_and_recognize(self) -> None:
        # 不在 GUI 线程等待声卡或模型。最后一小块音频也要带上。
        self._stop_event.set()

    def _record_loop(self, generation, stop) -> None:
        samples = []
        try:
            with microphone(self.SAMPLE_RATE // 20) as stream:
                for _ in range(int(self._AVERAGE_MAX_SECONDS * 20)):
                    if stop.is_set():
                        break
                    data, _ = stream.read(self.SAMPLE_RATE // 20)
                    samples.append(data.copy())
            if generation != self._generation:
                return
            self._result.emit(generation, "recorded", "")
            text = self.transcribe(np.concatenate(samples).reshape(-1)) if samples else ""
            self._result.emit(generation, "done", text)
        except Exception as exc:
            self._result.emit(generation, "error", str(exc))

    def transcribe(self, audio: np.ndarray) -> str:
        segments, _ = self._get_model().transcribe(
            audio, language=self.language, beam_size=5, vad_filter=True)
        return "".join(s.text for s in segments).strip()

    def _get_model(self):
        if not self._service_enabled():
            raise RuntimeError("语音服务已关闭")
        if self._model is None:
            with self._model_lock:
                if self._model is None:    # 双重检查
                    _patch_hf_download()
                    # 优先用本地 cache（避免 hf-mirror 间歇性卡死 / SSL 报错）
                    local_path = _resolve_local_model_path(self.model_size)
                    if local_path is not None:
                        log.info("加载 faster-whisper 模型 %s (本地缓存: %s)",
                                 self.model_size, local_path)
                        from faster_whisper import WhisperModel
                        self._model = WhisperModel(
                            local_path, device="cpu", compute_type="int8")
                    else:
                        log.info("加载 faster-whisper 模型 %s (首次较慢，需下载)…",
                                 self.model_size)
                        from faster_whisper import WhisperModel
                        self._model = WhisperModel(
                            self.model_size, device="cpu", compute_type="int8",
                            local_files_only=True)
                    self.model_loaded.emit(self._model)
        return self._model


_LOCAL_MODEL_NAMES = {
    "tiny": "faster-whisper-tiny",
    "tiny.en": "faster-whisper-tiny.en",
    "base": "faster-whisper-base",
    "base.en": "faster-whisper-base.en",
    "small": "faster-whisper-small",
    "small.en": "faster-whisper-small.en",
    "medium": "faster-whisper-medium",
    "medium.en": "faster-whisper-medium.en",
    "large-v1": "faster-whisper-large-v1",
    "large-v2": "faster-whisper-large-v2",
    "large-v3": "faster-whisper-large-v3",
}


def _resolve_local_model_path(model_size_or_id: str):
    """从 HF Hub 本地 cache 找 faster-whisper 模型 snapshot 目录。

    返回 snapshot 目录路径（model.bin 所在目录），或 None（cache miss）。
    """
    from pathlib import Path
    # 直接路径
    p = Path(model_size_or_id).expanduser()
    if p.is_dir() and (p / "model.bin").is_file():
        return str(p)
    # 映射 tiny → faster-whisper-tiny
    repo_id = _LOCAL_MODEL_NAMES.get(model_size_or_id, model_size_or_id)
    if "/" not in repo_id:
        repo_id = f"Systran/{repo_id}"
    cache_root = Path.home() / ".cache" / "huggingface" / "hub"
    repo_dir = cache_root / f"models--{repo_id.replace('/', '--')}"
    if not repo_dir.is_dir():
        return None
    snapshots = repo_dir / "snapshots"
    if not snapshots.is_dir():
        return None
    # 取最新 snapshot（按 mtime）
    candidates = [d for d in snapshots.iterdir() if d.is_dir()]
    if not candidates:
        return None
    latest = max(candidates, key=lambda d: d.stat().st_mtime)
    if not (latest / "model.bin").is_file():
        return None
    return str(latest)


def _patch_hf_download() -> None:
    """HuggingFace 环境变量补丁（**不要 monkey-patch hf_hub_download**）。

    只设环境变量。之前试过 monkey-patch `huggingface_hub.hf_hub_download`，
    反而让 WhisperModel 构造内部死循环（patch 破坏了其本地 cache 解析路径）。
    本地 cache 命中由 _get_model 的 _resolve_local_model_path 显式处理——
    本地有就直接传本地路径给 WhisperModel，根本不进下载流程。
    """
    import os
    os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
