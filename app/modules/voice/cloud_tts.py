"""云端语音协议适配；沿用 TTS 的缓存、播放队列与口型同步。"""
from __future__ import annotations

import base64
import hashlib
import io
import wave
from pathlib import Path
from urllib.parse import urlsplit

from app.modules.voice.voice import TTS, _strip_emojis


class CloudTTS(TTS):
    cache_ext = ".wav"

    def __init__(self, *, protocol: str, api_key: str, base_url: str, model: str,
                 voice: str = "", ref_audio: str = "", instruction: str = "",
                 auth: str = "bearer", root: Path | None = None,
                 default_profile_name: str = "",
                 cache_dir: str | Path = "assets/tts_cache"):
        if protocol not in ("xiaomi", "openai"):
            raise ValueError("未知的云端语音协议")
        if auth not in ("api-key", "bearer"):
            raise ValueError("语音鉴权方式只能为 api-key 或 bearer")
        parts = urlsplit(base_url)
        if (parts.scheme not in ("https", "http") or not parts.hostname
                or parts.username or parts.password or parts.query or parts.fragment):
            raise ValueError("语音 API 地址需为完整 HTTP(S) 地址，不能包含密钥或查询参数")
        if not api_key.strip():
            raise ValueError("请先填写当前语音服务的 API Key")
        if not model.strip():
            raise ValueError("请先填写语音模型名称")
        super().__init__(voice=voice, cache_dir=cache_dir)
        self.protocol = protocol
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model.strip()
        self.ref_audio = ref_audio
        self.default_profile_name = default_profile_name
        self.instruction = instruction.strip()
        self.auth = auth
        self.root = Path(root or Path.cwd())

    def _reference(self, profile=None) -> Path:
        # 当前音色的自定义参考优先；显式试听其他音色时仍用其自己的样本。
        current = profile is None or (self.default_profile_name
                                     and getattr(profile, "name", "") == self.default_profile_name)
        ref = ((self.ref_audio if current else "")
               or getattr(profile, "ref_audio", "") or self.ref_audio)
        if not ref:
            raise ValueError("小米克隆模型需要参考音频，请选择大肥鱼音色或填写参考音频路径")
        path = Path(ref).expanduser()
        return path if path.is_absolute() else self.root / path

    @property
    def cloning(self) -> bool:
        return self.protocol == "xiaomi" and "voiceclone" in self.model

    def _profile_tag(self, profile) -> str:
        reference = ""
        if self.cloning:
            path = self._reference(profile)
            try:
                stat = path.stat()
                reference = f"{path.resolve()}:{stat.st_size}:{stat.st_mtime_ns}"
            except OSError:
                reference = str(path)
        # 相同文本在不同服务、模型、参考音色或风格下不可共用缓存。
        identity = ("stable-clone-v1", self.protocol, self.base_url, self.model, self.voice,
                    self.instruction, reference)
        return "cloud:" + hashlib.sha256(repr(identity).encode()).hexdigest()

    def _voice_tag(self) -> str:
        return self._profile_tag(None)

    def _speak_blocking(self, text: str, profile=None, prosody=None) -> None:
        # 克隆请求不随情绪改变，缓存身份也必须一致，避免重合成抽到另一种声线。
        super()._speak_blocking(text, profile, None if self.cloning else prosody)

    def set_voice(self, profile=None) -> None:
        if self.cloning and profile is not None and getattr(profile, "ref_audio", ""):
            self.ref_audio = profile.ref_audio
            self.default_profile_name = getattr(profile, "name", "")

    def _clone_data(self, profile) -> str:
        path = self._reference(profile)
        if path.suffix.lower() not in (".wav", ".mp3"):
            raise ValueError("小米音色克隆仅支持 wav/mp3 参考音频")
        try:
            # 先限制读取大小；官方限制的是 Base64 编码后的大小。
            with path.open("rb") as stream:
                sample = stream.read(7_864_321)
        except OSError:
            raise ValueError("参考音频不存在或无法读取，请重新选择音色") from None
        if not sample or 4 * ((len(sample) + 2) // 3) > 10 * 1024 * 1024:
            raise ValueError("参考音频为空或编码后超过 10 MB，请使用较短的 wav/mp3")
        mime = "audio/wav" if path.suffix.lower() == ".wav" else "audio/mpeg"
        return f"data:{mime};base64," + base64.b64encode(sample).decode("ascii")

    async def _synthesize(self, text: str, out_path: Path, profile=None, prosody=None) -> None:
        import httpx

        if not self.service_enabled:
            raise RuntimeError("语音服务已关闭")
        clean = _strip_emojis(text)
        if not clean:
            raise ValueError("没有可朗读的文本")
        headers = ({"api-key": self.api_key} if self.auth == "api-key"
                   else {"Authorization": f"Bearer {self.api_key}"})
        if self.protocol == "xiaomi":
            style = self.instruction
            # 克隆以保存的参考和指令为准，情绪标签不应隐式改变声线与语速。
            if prosody and not self.cloning:
                style += " 用自然的情绪朗读，语速变化为" + str(prosody.get("rate", "+0%")) + "。"
            payload = {
                "model": self.model,
                "messages": [{"role": "user", "content": style},
                             {"role": "assistant", "content": clean}],
                "audio": {"format": "wav", "voice": self._clone_data(profile)
                          if self.cloning else self.voice or "mimo_default"},
                "stream": False,
            }
            if "voicedesign" in self.model:
                # 音色设计使用 user 指令描述声音，不接受预置音色或参考音频。
                payload["audio"] = {"format": "wav"}
            endpoint = "/chat/completions"
        else:
            payload = {"model": self.model, "input": clean, "voice": self.voice or "alloy",
                       "response_format": "wav"}
            if self.instruction:
                payload["instructions"] = self.instruction
            if prosody and "rate" in prosody:
                try:
                    payload["speed"] = max(0.25, min(4.0, 1 + float(prosody["rate"].strip("%")) / 100))
                except (TypeError, ValueError):
                    pass
            endpoint = "/audio/speech"
        try:
            async with httpx.AsyncClient(timeout=120, follow_redirects=False) as client:
                response = await client.post(self.base_url + endpoint, headers=headers, json=payload)
        except httpx.RequestError:
            # 不透传请求对象或供应商响应，避免鉴权信息进入日志和控制台。
            raise RuntimeError("云端语音连接失败或超时，请检查服务地址和网络") from None
        if not response.is_success:
            reasons = {401: "密钥无效", 403: "账号没有语音权限", 429: "额度不足或请求过于频繁",
                       400: "模型、音色或参考音频不符合接口要求", 404: "地址或模型不存在"}
            raise RuntimeError(f"云端语音 HTTP {response.status_code}："
                               + reasons.get(response.status_code, "服务暂不可用"))
        try:
            if self.protocol == "xiaomi":
                encoded = response.json()["choices"][0]["message"]["audio"]["data"]
                audio = base64.b64decode(encoded, validate=True)
            else:
                audio = response.content
            with wave.open(io.BytesIO(audio), "rb") as wav:
                if wav.getnframes() <= 0:
                    raise ValueError("empty wave")
        except Exception:
            raise RuntimeError("语音接口没有返回有效 WAV 音频，请核对服务协议和模型") from None
        if not self.service_enabled:
            raise RuntimeError("语音服务已关闭")
        out_path.write_bytes(audio)
        # 聊天工具、试听与自动朗读的响度处理保持一致，不改变音高。
        from app.modules.voice.voice import _normalize_wav_loudness
        _normalize_wav_loudness(out_path)


def build_cloud_tts(character, root: Path) -> CloudTTS:
    """供桌面和独立语音工具共用，避免 MCP 导入桌面入口加载 Qt/ASR。"""
    engine = character.tts_engine
    prefix = "xiaomi" if engine == "xiaomi" else "openai_tts"
    ref = character.xiaomi_ref_audio
    profile = character.active_voice() if engine == "xiaomi" else None
    if not ref:
        ref = profile.ref_audio if profile is not None else ""
    return CloudTTS(
        protocol=engine, api_key=getattr(character, prefix + "_api_key"),
        base_url=getattr(character, prefix + "_base_url"), model=getattr(character, prefix + "_model"),
        voice=getattr(character, prefix + "_voice"), ref_audio=ref,
        instruction=getattr(character, prefix + "_instruction"),
        auth=character.xiaomi_auth if engine == "xiaomi" else "bearer",
        default_profile_name=profile.name if profile is not None else "",
        root=root, cache_dir=root / "assets/tts_cache",
    )
