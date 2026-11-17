"""聊天和控制台共用的头像选择、版本与上传处理。"""
from __future__ import annotations

import hashlib
import io
import warnings
from pathlib import Path

MAX_AVATAR_BYTES = 5 * 1024 * 1024


def resolve_avatar(root: Path, custom: str = "", sprite_dir: str = "assets/sprites") -> Path | None:
    root = Path(root).resolve()
    if custom:
        source = Path(custom)
        source = (source if source.is_absolute() else root / source).resolve()
        if avatar_allowed(root, source) and source.is_file():
            return source
    icon = root / "assets" / "icon.ico"
    if icon.is_file():
        return icon
    sprites = Path(sprite_dir)
    sprites = sprites if sprites.is_absolute() else root / sprites
    for name in ("Default", "Idle_tail", "Idle_shake", "Emotion_happy", "Idle_stars",
                 "Idle_yawning", "idle_calm", "idle_blink", "idle_bounce"):
        files = sorted((sprites / name).glob("*.png")) + sorted((sprites / name).glob("*.jpg"))
        if files:
            return files[0].resolve()
    return None


def avatar_allowed(root: Path, path: Path) -> bool:
    target = path.resolve()
    return target.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".ico"} and any(
        base.resolve() in target.parents for base in (root / "assets" / "avatars", root / "data" / "avatars"))


def avatar_revision(path: Path | None) -> str:
    try:
        stat = path.stat()
        return f"{stat.st_mtime_ns}-{stat.st_size}"
    except (AttributeError, OSError):
        return ""


def save_avatar(root: Path, data: bytes) -> Path:
    from PIL import Image, ImageOps, UnidentifiedImageError

    if not data or len(data) > MAX_AVATAR_BYTES:
        raise ValueError("请选择 5 MB 以内的 PNG、JPEG 或 WebP 图片")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data)) as image:
                if image.format not in {"PNG", "JPEG", "WEBP"} or image.width * image.height > 16_000_000:
                    raise ValueError("图片尺寸过大或格式不支持")
                image = ImageOps.exif_transpose(image).convert("RGBA")
                image = ImageOps.fit(image, (256, 256), method=Image.Resampling.LANCZOS)
                output = io.BytesIO()
                image.save(output, "PNG")
    except (OSError, UnidentifiedImageError, Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise ValueError("无法读取图片，请选择有效的 PNG、JPEG 或 WebP 文件") from exc
    content = output.getvalue()
    folder = Path(root) / "assets" / "avatars" / "uploads"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / (hashlib.sha256(content).hexdigest()[:24] + ".png")
    if not target.is_file():
        target.write_bytes(content)
    return target.resolve()
