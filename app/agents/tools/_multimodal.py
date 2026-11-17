"""通过远程 API 生成媒体；兼容 MiniMax、OpenAI 格式及旧版共享配置。"""

from __future__ import annotations

from app.core.paths import app_root
import base64
import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from contextvars import ContextVar
from functools import wraps
from pathlib import Path
from typing import Optional

import yaml

log = logging.getLogger(__name__)


_CONFIG: dict = {}
_CONFIG_PATH: Optional[Path] = None
_CONFIG_VERSION: Optional[tuple[int, int]] = None
_CONFIG_LOCK = threading.RLock()
_CALL_CONFIG: ContextVar[Optional[dict]] = ContextVar("multimodal_config", default=None)


def setup_config(cfg: dict, *, config_path: str | Path | None = None) -> None:
    """注入完整配置；提供路径时，在后续调用前重读已修改的配置文件。"""
    global _CONFIG, _CONFIG_PATH, _CONFIG_VERSION
    with _CONFIG_LOCK:
        _CONFIG = dict(cfg) if isinstance(cfg, dict) else {}
        _CONFIG_PATH = Path(config_path) if config_path else None
        _CONFIG_VERSION = None


def _refresh_config() -> None:
    global _CONFIG, _CONFIG_VERSION
    with _CONFIG_LOCK:
        if _CONFIG_PATH is None:
            return
        try:
            stat = _CONFIG_PATH.stat()
            version = (stat.st_mtime_ns, stat.st_size)
            if version == _CONFIG_VERSION:
                return
            cfg = yaml.safe_load(_CONFIG_PATH.read_text(encoding="utf-8-sig"))
            if not isinstance(cfg, dict):
                raise ValueError("配置根节点必须是对象")
            _CONFIG = cfg
            _CONFIG_VERSION = version
        except (OSError, ValueError, yaml.YAMLError) as error:
            raise RuntimeError("多模态配置读取失败，请检查 config.yaml") from error


def _cfg(key: str, default: str = "") -> str:
    """显式配置优先，其次环境变量；地址与密钥兼容从 llm 段继承。"""
    cfg = _CALL_CONFIG.get()
    cfg = _CONFIG if cfg is None else cfg
    v = cfg.get(key)
    if v:
        return str(v).strip()
    # multimodal 段
    mm = cfg.get("multimodal") or {}
    v = mm.get(key) if isinstance(mm, dict) else None
    if v:
        return str(v).strip()
    env = os.environ.get("MULTIMODAL_" + key.upper())
    if env and env.strip():
        return env.strip()
    llm = cfg.get("llm") or {}
    v = llm.get(key) if isinstance(llm, dict) and key in {"base_url", "api_key"} else None
    if v:
        return str(v).strip()
    return default


def _is_enabled() -> bool:
    cfg = _CALL_CONFIG.get()
    mm = (_CONFIG if cfg is None else cfg).get("multimodal")
    if mm is not None and not isinstance(mm, dict):
        return False
    enabled = mm.get("enabled", True) if isinstance(mm, dict) else True
    if isinstance(enabled, str):
        return enabled.strip().lower() not in ("false", "0", "no", "")
    return bool(enabled)


def _configured(fn):
    """每次生成固定配置快照，避免并发保存配置改变在途任务的地址与凭据。"""

    @wraps(fn)
    def call(*args, **kwargs):
        with _CONFIG_LOCK:
            _refresh_config()
            config = _CONFIG
        token = _CALL_CONFIG.set(config)
        try:
            return fn(*args, **kwargs)
        finally:
            _CALL_CONFIG.reset(token)

    return call


def available_actions() -> tuple[str, ...]:
    """只列出已配置的生成能力。"""
    try:
        _refresh_config()
        _check_or_raise("image")
    except (RuntimeError, ValueError):
        return ()
    return tuple(kind for kind in ("image", "video", "audio") if _cfg(kind + "_model"))


def _base_domain() -> str:
    """只按真实主机名判断，代理可用 provider 显式选择协议。"""
    host = (urllib.parse.urlsplit(_cfg("base_url")).hostname or "").lower()
    domains = ("minimax.cn", "minimax.io", "minimaxi.com", "minimaxi.cn", "minimaxi.chat")
    if any(host == domain or host.endswith("." + domain) for domain in domains):
        return "minimax"
    if host == "openai.com" or host.endswith(".openai.com"):
        return "openai"
    return "other"


def _provider() -> str:
    provider = _cfg("provider", "auto").lower()
    if provider == "auto":
        return "minimax" if _base_domain() == "minimax" else "openai"
    if provider not in {"minimax", "openai"}:
        raise RuntimeError(
            "本地生成功能已停用，请将 multimodal.provider 设为 minimax 或 openai 并配置远程 API"
        )
    return provider


def _endpoint_path(action: str) -> str:
    """按服务商与模型选择官方端点，无需填写工作流或模型文件路径。"""
    if _provider() == "minimax":
        return {
            "image": "image_generation",
            "video": "v2/video_generation",
            "audio": "music_generation" if _cfg("audio_model").startswith("music-") else "t2a_v2",
        }.get(action, "image_generation")
    return {
        "image": "images/generations",
        "video": "videos/generations",
        "audio": "audio/speech",
    }.get(action, "images/generations")


def _api_response(raw: bytes) -> dict:
    try:
        result = json.loads(raw) if raw else {}
    except (ValueError, UnicodeError) as error:
        raise RuntimeError("生成 API 返回的不是合法 JSON，请检查 API 地址") from error
    if not isinstance(result, dict):
        raise RuntimeError("生成 API 响应必须是 JSON 对象")
    base = result.get("base_resp")
    if isinstance(base, dict):
        code = base.get("status_code", base.get("statuscode", 0))
        if code not in (0, "0", None):
            raise RuntimeError(_api_error(str(code), str(base.get("status_msg", "请求失败"))))
    return result


def _api_error(code: str, detail: str) -> str:
    key = _cfg("api_key")
    if key:
        detail = detail.replace(key, "[REDACTED]")
    business = re.search(r'"status_?code"\s*:\s*"?(\d+)', detail)
    label = f"{code} / {business[1]}" if business else code
    if (
        code in {"401", "403", "1004"}
        or "login fail" in detail.lower()
        or business
        and business[1] == "1004"
    ):
        return (
            f"MiniMax/API 鉴权失败 ({label})：API key 与 base_url 不匹配或没有该模型权限。"
            "请在控制台单独配置多模态 API Key；M Plan 订阅 Key 的可用范围请核对套餐详情，"
            "不要默认与按量付费多模态 Key 通用。"
        )
    return f"生成 API 错误 {code}: {detail[:500]}"


def _request_json(req, timeout: float) -> dict:
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(64 * 1024 * 1024 + 1)
            if len(raw) > 64 * 1024 * 1024:
                raise RuntimeError("生成 API 响应过大")
            return _api_response(raw)
    except urllib.error.HTTPError as e:
        body_text = e.read(4096).decode("utf-8", errors="replace") if e.fp else ""
        raise RuntimeError(_api_error(str(e.code), body_text)) from e
    except urllib.error.URLError as e:
        raise RuntimeError(f"网络错误: {e.reason}") from e
    except (TimeoutError, OSError) as e:
        raise RuntimeError("生成 API 连接超时或连接中断") from e


def _api_request(url, *, headers, data=None, method="GET"):
    """鉴权仅发送给配置的入口，不随 HTTP 重定向转发。"""
    headers = dict(headers)
    authorization = headers.pop("Authorization", "")
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    if authorization:
        req.add_unredirected_header("Authorization", authorization)
    return req


def _post_json(url: str, body: dict, headers: dict, timeout: int = 120) -> dict:
    req = _api_request(url, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST")
    return _request_json(req, timeout)


def _extract_first_url(data_obj, kind: str) -> Optional[str]:
    """从 multimodal 响应里取第一个 URL 或 base64, 兼容多种 schema。

    MiniMax 官方 (image-01):
        data: {image_urls: ["https://..."], image_base64: ["..."]}
    MiniMax 代理 / OpenAI 兼容:
        data: [{url: "https://..."}, {b64_json: "..."}]
        data: [{"url": "..."}]
    其他 (智谱 / 阿里) 多半走 OpenAI 兼容。
    """
    if isinstance(data_obj, dict):
        # 官方 image: data.image_urls / data.image_base64
        urls = data_obj.get("image_urls")
        if isinstance(urls, list) and urls:
            return str(urls[0])
        if isinstance(urls, str) and urls:
            return urls
        b64s = data_obj.get("image_base64")
        if isinstance(b64s, list) and b64s:
            return "data:image/png;base64," + str(b64s[0])
        if isinstance(b64s, str) and b64s:
            return "data:image/png;base64," + b64s
    if isinstance(data_obj, list) and data_obj:
        first = data_obj[0]
        if isinstance(first, dict):
            url = (
                first.get("url")
                or first.get("image_url")
                or first.get("audio_url")
                or first.get("video_url")
                or ""
            )
            if url:
                return str(url)
            b64 = first.get("b64_json") or first.get("image_base64") or ""
            if b64:
                mime = "audio/mpeg" if kind == "audio" else "image/png"
                return f"data:{mime};base64,{b64}"
    return None


def _uploads_dir() -> Path:
    """base64 响应落盘到 assets/uploads/ 时用。"""
    d = app_root() / "assets" / "uploads"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _download_to_uploads(url_or_data: str, kind: str) -> str:
    """持久化产物，避免远程链接过期；下载逐跳检查公网地址并限制体积。"""
    if url_or_data.startswith("file:///"):
        return url_or_data  # 已经在本地, 不动

    ext_map = {
        "image": "png",  # 通用后缀, 真实后缀从 URL/MIME 推断会更准但 chat 渲染不挑
        "video": "mp4",
        "audio": "mp3",
    }
    ext = ext_map.get(kind, "bin")
    fn = f"multimodal_{kind}_{uuid.uuid4().hex}.{ext}"
    target = _uploads_dir() / fn
    limit = (256 if kind == "video" else 32) * 1024 * 1024
    try:
        if url_or_data.startswith("data:"):
            b64 = url_or_data.split(",", 1)[1]
            if len(b64) > (limit + 2) // 3 * 4:
                raise ValueError("媒体内容过大")
            content = base64.b64decode(b64, validate=True)
            if not content or len(content) > limit:
                raise ValueError("媒体内容为空或过大")
            target.write_bytes(content)
        elif url_or_data.startswith(("http://", "https://")):
            from app.core.network.public_http import public_stream

            deadline = time.monotonic() + 120
            received = 0
            with public_stream(url_or_data, deadline=deadline) as (response, _):
                with target.open("wb") as output:
                    for chunk in response.iter_bytes(65536):
                        received += len(chunk)
                        if received > limit or time.monotonic() >= deadline:
                            raise ValueError("媒体内容过大或下载超时")
                        output.write(chunk)
            if not received:
                raise ValueError("媒体内容为空")
        else:
            raise ValueError("媒体结果必须为 HTTP(S) URL 或 base64 数据")
    except Exception as error:
        target.unlink(missing_ok=True)
        raise RuntimeError(f"保存 {kind} 产物失败: {type(error).__name__}") from error
    return target.resolve().as_uri()


def _build_endpoint_url(action: str) -> str:
    base = (_cfg("video_base_url") if action == "video" else "") or _cfg("base_url")
    base = base.rstrip("/")
    if _provider() == "minimax":
        base = base.removesuffix("/v1").removesuffix("/v2")
        if action != "video":
            base += "/v1"
    return f"{base}/{_endpoint_path(action)}"


def _build_headers() -> dict:
    return {
        "Authorization": f"Bearer {_cfg('api_key')}",
        "Content-Type": "application/json",
    }


def _check_or_raise(action: str) -> None:
    _provider()
    if not _is_enabled():
        raise RuntimeError("多模态 API 已关闭，请在控制台配置页启用")
    if not _cfg("base_url"):
        raise RuntimeError("multimodal.base_url 没填，请在控制台填写远程 API 地址")
    if not _cfg("api_key"):
        raise RuntimeError("multimodal.api_key 没填，请在控制台填写多模态 API Key")
    for field in ("base_url", "video_base_url") if action == "video" else ("base_url",):
        value = _cfg(field)
        if not value:
            continue
        url = urllib.parse.urlsplit(value)
        if (
            url.scheme not in {"http", "https"}
            or not url.hostname
            or url.username
            or url.password
            or url.query
            or url.fragment
        ):
            raise RuntimeError(f"multimodal.{field} 必须是不含凭据、查询参数的 HTTP(S) 服务地址")
        try:
            port = url.port
        except ValueError as error:
            raise RuntimeError(f"multimodal.{field} 端口无效") from error
        if port == 8188 or url.hostname.lower() in {"localhost", "127.0.0.1", "::1"}:
            raise RuntimeError("不再连接本地生成服务，请配置 MiniMax 等远程 API 地址")


def _image_options(model: str, options: dict) -> dict:
    aspect = options.get("aspect_ratio")
    size = options.get("size")
    if not aspect and not size:
        aspect = _cfg("aspect_ratio")
        if not aspect:
            size = _cfg("image_size")
            if not size:
                aspect = "1:1"
    if aspect:
        if aspect not in {"1:1", "16:9", "4:3", "3:2", "2:3", "3:4", "9:16", "21:9"}:
            raise RuntimeError("图片宽高比不受 MiniMax 支持")
        if model == "image-01-live" and aspect == "21:9":
            raise RuntimeError("image-01-live 不支持 21:9")
        return {"aspect_ratio": aspect}
    match = re.fullmatch(r"(\d{3,4})[xX](\d{3,4})", str(size))
    if not match:
        raise RuntimeError("图片尺寸格式应为 1024x1024")
    width, height = map(int, match.groups())
    if model == "image-01-live":
        from fractions import Fraction

        ratio = str(Fraction(width, height)).replace("/", ":") if width != height else "1:1"
        return _image_options(model, {"aspect_ratio": ratio})
    if any(not 512 <= value <= 2048 or value % 8 for value in (width, height)):
        raise RuntimeError("MiniMax 图片宽高须为 512–2048 之间的 8 的倍数")
    return {"width": width, "height": height}


@_configured
def generate_image(prompt: str, **kwargs) -> str:
    """调用远程图片 API，保存产物并返回本地 file URL。"""
    if not prompt or not prompt.strip():
        raise RuntimeError("generate_image: prompt 不能为空")
    _check_or_raise("image")
    model = _cfg("image_model") or "image-01"
    is_minimax = _provider() == "minimax"

    if is_minimax:
        if len(prompt.strip()) > 1500:
            raise RuntimeError("MiniMax 图片描述不能超过 1500 字符")
        body = {
            "model": model,
            "prompt": prompt.strip(),
            "n": int(kwargs.get("n", 1)),
            "response_format": "url",
            **_image_options(model, kwargs),
        }
        if not 1 <= body["n"] <= 9:
            raise RuntimeError("MiniMax 图片数量须为 1–9")
    else:
        # OpenAI / 代理 schema
        size = str(kwargs.get("size") or _cfg("image_size", "1024x1024"))
        body = {
            "model": model,
            "prompt": prompt.strip(),
            "n": int(kwargs.get("n", 1)),
            "size": size,
        }
    log.info("multimodal.generate_image model=%s prompt=%s", model, prompt[:60])
    resp = _post_json(_build_endpoint_url("image"), body, _build_headers())
    url = _extract_first_url(resp.get("data"), "image")
    if not url:
        raise RuntimeError("图片 API 响应缺少 data.image_urls / image_base64 / url / b64_json")
    # 落盘到项目 assets/uploads/, 返回 file:// 路径
    return _download_to_uploads(url, "image")


@_configured
def generate_video(prompt: str, **kwargs) -> str:
    """提交远程视频任务、等待完成并保存产物。"""
    if not prompt or not prompt.strip():
        raise RuntimeError("generate_video: prompt 不能为空")
    _check_or_raise("video")
    model = _cfg("video_model") or "MiniMax-H3"
    is_minimax = _provider() == "minimax"

    if is_minimax:
        ratio = kwargs.get("ratio") or _cfg("video_ratio", "16:9")
        duration = int(kwargs.get("duration_seconds", _cfg("duration_seconds", "6")))
        minimum = 5 if model == "MiniMax-H3-Max" else 4
        if not minimum <= duration <= 15:
            raise RuntimeError(f"{model} 视频时长须为 {minimum}–15 秒")
        resolution = str(kwargs.get("resolution") or _cfg("video_resolution", "768P")).upper()
        allowed = {"768P", "2K"} if model == "MiniMax-H3" else {"480P", "768P"}
        if resolution not in allowed:
            raise RuntimeError(f"{model} 分辨率须为 {' / '.join(sorted(allowed))}")
        if ratio not in {"21:9", "16:9", "4:3", "1:1", "3:4", "9:16"}:
            raise RuntimeError("MiniMax 文生视频宽高比无效")
        body = {
            "model": model,
            "content": [{"type": "text", "text": prompt.strip()}],
            "ratio": ratio,
            "duration": duration,
            "resolution": resolution,
        }
        timeout_s = max(5, min(900, int(kwargs.get("timeout_s") or _cfg("video_timeout_s", "600"))))
        log.info(
            "multimodal.generate_video model=%s duration=%s resolution=%s prompt=%s",
            model,
            duration,
            body["resolution"],
            prompt[:60],
        )
        resp = _post_json(_build_endpoint_url("video"), body, _build_headers())
        task_id = resp.get("task_id") or ""
        if not task_id:
            raise RuntimeError("MiniMax 视频创建响应缺少 task_id")
        return _download_to_uploads(_poll_video_task(task_id, timeout_s), "video")

    # 非 MiniMax: 同步 schema
    duration = int(kwargs.get("duration_seconds") or _cfg("duration_seconds", 6))
    body = {
        "model": model,
        "prompt": prompt.strip(),
        "duration_seconds": duration,
    }
    log.info(
        "multimodal.generate_video model=%s duration=%s prompt=%s", model, duration, prompt[:60]
    )
    resp = _post_json(_build_endpoint_url("video"), body, _build_headers())
    url = _extract_first_url(resp.get("data"), "video")
    if not url:
        url = resp.get("url") or resp.get("video_url") or ""
    if not url:
        raise RuntimeError("视频 API 响应缺少 url / video_url")
    return _download_to_uploads(url, "video")


def _poll_video_task(task_id: str, timeout_s: int = 600) -> str:
    """只重试暂时性错误；使用单调时钟与同一任务的总等待预算。"""
    base = _build_endpoint_url("video").removesuffix("v2/video_generation")
    url = f"{base}v2/query/video_generation/{urllib.parse.quote(str(task_id), safe='')}"
    headers = _build_headers()
    deadline = time.monotonic() + max(5, timeout_s)
    poll_interval = max(0.1, min(10, float(_cfg("video_poll_interval_s", "3"))))
    while time.monotonic() < deadline:
        try:
            req = _api_request(url, headers=headers)
            body = _request_json(req, timeout=max(0.1, min(30, deadline - time.monotonic())))
        except RuntimeError as error:
            cause = error.__cause__
            if isinstance(cause, urllib.error.HTTPError):
                if cause.code != 429 and cause.code < 500:
                    raise
            elif not isinstance(cause, (urllib.error.URLError, TimeoutError)):
                raise
            time.sleep(min(poll_interval, max(0, deadline - time.monotonic())))
            continue
        task = body.get("task") or {}
        status = task.get("status") or ""
        if status == "succeeded":
            content = task.get("content") or {}
            url_out = content.get("url") or ""
            if url_out:
                return url_out
            raise RuntimeError("视频任务成功，但响应中缺少 content.url")
        elif status in ("failed", "cancelled", "expired"):
            err = task.get("error") or {}
            message = err.get("message") if isinstance(err, dict) else str(err)
            raise RuntimeError(f"video 任务 {status}: {message or err}")
        elif status not in {"queued", "running", "pending", "processing"}:
            raise RuntimeError(f"视频任务返回未知状态: {str(status)[:80]}")
        time.sleep(min(poll_interval, max(0, deadline - time.monotonic())))
    raise RuntimeError(
        f"视频任务 {task_id} 在 {timeout_s}s 内未完成；远端任务可能继续运行，请勿重复提交"
    )


@_configured
def generate_audio(prompt: str, **kwargs) -> str:
    """调用远程语音或音乐 API，保存音频并返回本地 file URL。"""
    if not prompt or not prompt.strip():
        raise RuntimeError("generate_audio: prompt 不能为空")
    _check_or_raise("audio")
    model = _cfg("audio_model") or "speech-2.8-hd"
    is_minimax = _provider() == "minimax"

    if is_minimax and "t2a_v2" in _endpoint_path("audio"):
        # TTS 同步: model + text + voice_setting.voice_id (MiniMax t2a_v2 嵌套 schema)
        body = {
            "model": model,
            "text": prompt.strip(),
            "stream": False,
            "voice_setting": {
                "voice_id": kwargs.get("voice_id") or _cfg("audio_voice_id", "female-yujie"),
            },
        }
    elif is_minimax and "music" in _endpoint_path("audio"):
        body = {
            "model": model,
            "prompt": prompt.strip(),
            "lyrics_optimizer": True,
            "stream": False,
            "output_format": "url",
        }
    else:
        body = {
            "model": model,
            "input": prompt.strip(),
            "voice": kwargs.get("voice_id") or _cfg("audio_voice_id", "alloy"),
        }
    log.info("multimodal.generate_audio model=%s prompt=%s", model, prompt[:60])
    if not is_minimax:
        req = _api_request(
            _build_endpoint_url("audio"),
            data=json.dumps(body).encode("utf-8"),
            headers=_build_headers(),
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=120) as response:
                content = response.read(32 * 1024 * 1024 + 1)
            if not content or len(content) > 32 * 1024 * 1024:
                raise RuntimeError("音频 API 返回空内容或音频过大")
        except urllib.error.HTTPError as error:
            raise RuntimeError(_api_error(str(error.code), str(error.reason))) from error
        return _download_to_uploads(
            "data:audio/mpeg;base64," + base64.b64encode(content).decode("ascii"), "audio"
        )
    resp = _post_json(_build_endpoint_url("audio"), body, _build_headers())
    # MiniMax t2a_v2 同步返回: data.audio 是 hex 字符串（不是 URL）
    data = resp.get("data") or {}
    if isinstance(data, dict):
        # audio 是 hex 字符串（之前 _extract_first_url 不认）—— 落盘为 mp3
        hex_audio = data.get("audio")
        if isinstance(hex_audio, str) and hex_audio:
            if hex_audio.startswith(("https://", "http://")):
                return _download_to_uploads(hex_audio, "audio")
            try:
                content = bytes.fromhex(hex_audio)
            except ValueError as error:
                raise RuntimeError("MiniMax 返回的音频编码无效") from error
            return _download_to_uploads(
                "data:audio/mpeg;base64," + base64.b64encode(content).decode("ascii"), "audio"
            )
    url = _extract_first_url(data, "audio")
    if not url:
        url = resp.get("url") or resp.get("audio_url") or ""
    if not url:
        raise RuntimeError("音频 API 响应缺少 audio / audio_url / url")
    # 落盘
    return _download_to_uploads(url, "audio")


def register(reg, **_kwargs) -> None:
    """注册到 ToolRegistry. cfg 走 setup_config() module-level 注入 (上面)。"""
    from ._core import Tool

    reg.register(
        Tool(
            name="generate_image",
            description=(
                "通过远程 API 生成图片并保存到本地，返回 file URL。\n"
                "参数: prompt (str) — 描述要生成的图片。\n"
                "配置: config.yaml 的 multimodal 段 (base_url / api_key / image_model)。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "prompt": {"type": "string", "description": "要生成的图片描述"},
                    "size": {
                        "type": "string",
                        "default": "1024x1024",
                        "description": "图片尺寸, 如 1024x1024 / 1536x1024",
                    },
                },
                "required": ["prompt"],
            },
            fn=generate_image,
        )
    )

    reg.register(
        Tool(
            name="generate_video",
            description=(
                "通过远程 API 生成短视频并保存到本地，返回 file URL。\n"
                "参数: prompt (str) — 描述要生成的视频。\n"
                "配置: config.yaml 的 multimodal 段 (base_url / api_key / video_model)。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "prompt": {"type": "string", "description": "要生成的视频描述"},
                    "duration_seconds": {"type": "integer", "default": 4},
                },
                "required": ["prompt"],
            },
            fn=generate_video,
        )
    )

    reg.register(
        Tool(
            name="generate_audio",
            description=(
                "通过远程 API 生成音频或音乐并保存到本地，返回 file URL。\n"
                "配置: config.yaml 的 multimodal 段 (audio_model)。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "prompt": {"type": "string", "description": "要生成的音频描述"},
                },
                "required": ["prompt"],
            },
            fn=generate_audio,
        )
    )


__all__ = [
    "register",
    "setup_config",
    "generate_image",
    "generate_video",
    "generate_audio",
]
