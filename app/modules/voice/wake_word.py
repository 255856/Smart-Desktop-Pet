"""本地关键词与短时连续对话。只在明确开启时创建监听线程。"""
from collections import deque
from pathlib import Path
import re
import tempfile
import threading

import numpy as np

from app.core.qt.qt_compat import QObject, Signal
from .asr import microphone

RATE = 16000
BLOCK = 1536
STEP = BLOCK / RATE


def keywords(value):
    words = list(dict.fromkeys(w for w in re.split(r"[,，、\s]+", value.strip()) if w))
    if not 1 <= len(words) <= 5 or not all(re.fullmatch(r"[\u4e00-\u9fff]{2,10}", w) for w in words):
        raise ValueError("请填 1 至 5 个中文唤醒词，用逗号分隔，每个 2 至 10 字。")
    return words


def keyword_line(word):
    from pypinyin import Style, lazy_pinyin
    initials = lazy_pinyin(word, style=Style.INITIALS, strict=False)
    finals = lazy_pinyin(word, style=Style.FINALS_TONE, strict=False)
    return " ".join(part for pair in zip(initials, finals, strict=True) for part in pair if part) + " @" + word


def command_only(text, words):
    """Whisper 可能把名字写成同音字。只忽略开头的称呼。"""
    from pypinyin import lazy_pinyin
    text = text.strip(" ，。！？、,.!?")
    for word in sorted(words, key=len, reverse=True):
        if lazy_pinyin(text[:len(word)]) == lazy_pinyin(word):
            text = text[len(word):].lstrip(" ，。！？、,.!?")
            break
    return text


class Spotter:
    def __init__(self, directory: Path, words):
        import sherpa_onnx
        files = {kind: str(directory / f"{kind}.onnx") for kind in ("encoder", "decoder", "joiner")}
        tokens = directory / "tokens.txt"
        if not all(Path(p).is_file() for p in [*files.values(), tokens]):
            raise FileNotFoundError("未安装中文唤醒模型，见语音使用说明。")
        vocab = {line.split()[0] for line in tokens.read_text("utf-8").splitlines() if line.strip()}
        lines = [keyword_line(word) for word in words]
        if any(token not in vocab for line in lines for token in line.split()[:-1]):
            raise ValueError("当前模型不支持这个读音，请更换唤醒词。")
        # 库初始化时读入词表。只写音节和唤醒词，不写录音。
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "words.txt"
            path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            self.engine = sherpa_onnx.KeywordSpotter(
                **files, tokens=str(tokens), keywords_file=str(path), num_threads=1, provider="cpu")
        self.reset()

    def reset(self):
        self.stream = self.engine.create_stream()
        self.elapsed = 0.0
        self.last_keyword = ""

    def feed(self, samples):
        self.stream.accept_waveform(RATE, samples)
        self.elapsed += len(samples) / RATE
        while self.engine.is_ready(self.stream):
            self.engine.decode_stream(self.stream)
            # 读取会消费这次结果。分两次取词和时间戳会丢掉定位信息。
            result = self.engine.keyword_spotter.get_result(self.stream)
            if result.keyword:
                self.last_keyword = result.keyword.strip()
                times = result.timestamps
                # 末音时间指向韵母起点，略过约 120ms 尾音，保留紧跟称呼的指令。
                return max(0.15, min(0.85, self.elapsed - times[-1] - .12)) if times else .45
        return 0.0


class Endpoint:
    def __init__(self, wait):
        self.wait = wait
        self.elapsed = self.silence = 0
        self.started = False

    def tick(self, speech):
        self.elapsed += STEP
        self.started |= speech
        self.silence = 0 if speech else self.silence + STEP
        if self.started and (self.silence >= .8 or self.elapsed >= 30):
            return "recognize"
        if not self.started and self.elapsed >= self.wait:
            return "expired"
        return ""


class WakeWordRecognizer(QObject):
    """采音、关键词、判停和转写都在工作线程；Qt 线程独占发送和显示。"""
    status = Signal(str)

    def __init__(self, directory, words, recognizer, playback_busy):
        super().__init__()
        self.directory, self.words = directory, words
        self.recognizer = recognizer
        self.playback_busy = playback_busy
        self.cancel = threading.Event()
        self.paused = threading.Event()
        self.follow_up = False
        self.revision = 0
        self.thread = threading.Thread(target=self._run, name="wake-word", daemon=True)
        self._event.connect(self._dispatch)

    _event = Signal(int, str, str)
    command = Signal(str)
    failed = Signal(str)

    def _dispatch(self, revision, kind, value):
        if self.cancel.is_set() or (kind != "error" and self.revision != revision):
            return
        if kind == "text":
            self.command.emit(value)
        elif kind == "error":
            self.failed.emit(value)
        else:
            self.status.emit(kind)

    def suspend(self):
        self.revision += 1
        self.paused.set()

    def resume(self, follow_up=False):
        self.revision += 1
        self.follow_up = follow_up
        self.paused.clear()

    def close(self):
        self.cancel.set()
        self.suspend()

    def _run(self):
        try:
            from faster_whisper.vad import get_vad_model
            self.vad = get_vad_model()
            self.spotter = Spotter(self.directory, self.words)
            while not self.cancel.is_set():
                if self.paused.is_set() or self.playback_busy():
                    self.cancel.wait(.12)
                    continue
                rev = self.revision
                audio = self._listen(rev)
                if self.cancel.is_set() or rev != self.revision:
                    continue
                if audio is None:
                    self.cancel.wait(.15)
                    continue
                self._event.emit(rev, "recognizing", "")
                text = command_only(self.recognizer.transcribe(audio), self.words)
                del audio
                if rev != self.revision or self.cancel.is_set():
                    continue
                if not text or text in ("取消", "算了", "不用了", "停止", "结束对话", "再见", "結束對話", "再見"):
                    self.follow_up = False
                    self._event.emit(rev, "empty" if not text else "idle", "")
                    continue
                self.paused.set()
                self._event.emit(rev, "text", text)
        except Exception as exc:
            if not self.cancel.is_set():
                self._event.emit(self.revision, "error", str(exc))

    def _listen(self, rev):
        self.spotter.reset()
        end = Endpoint(10) if self.follow_up else None
        self.follow_up = False
        ring = deque(maxlen=10)
        frames = []
        if rev != self.revision or self.paused.is_set() or self.cancel.is_set() or self.playback_busy():
            return None
        with microphone(BLOCK) as stream:
            self._event.emit(rev, "follow" if end else "ready", "")
            while rev == self.revision and not self.cancel.is_set() and not self.paused.is_set():
                samples, overflow = stream.read(BLOCK)
                if overflow or self.playback_busy():
                    self._event.emit(rev, "idle", "")
                    return None
                samples = samples.reshape(-1).copy()
                ring.append(samples)
                if end is None:
                    tail = self.spotter.feed(samples)
                    if tail:
                        frames.append(np.concatenate(ring)[-int(RATE * tail):])
                        ring.clear()
                        end = Endpoint(8)
                        self._event.emit(rev, "listening", "")
                    continue
                frames.append(samples)
                scores = self.vad(np.concatenate(ring))
                speech = bool(np.max(scores[-3:]) >= .5)
                if speech and not end.started and end.wait == 10:
                    self._event.emit(rev, "listening", "")
                result = end.tick(speech)
                if result == "expired":
                    self._event.emit(rev, "idle", "")
                    return None
                if result == "recognize":
                    return np.concatenate(frames)
        return None
