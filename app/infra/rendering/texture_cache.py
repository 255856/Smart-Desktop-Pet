"""为桌面小窗生成派生贴图，避免 Chromium 常驻原尺寸解码图和 GPU 副本。"""
from __future__ import annotations

import hashlib
import os
import tempfile
import threading
from pathlib import Path

_LOCK = threading.Lock()


def texture_limit() -> int:
    """0 保留原画质；环境变量在下次加载模型时生效。"""
    try:
        value = int(os.environ.get("DESKTOP_PET_LIVE2D_TEXTURE_LIMIT", "2048"))
    except ValueError:
        value = 2048
    return 0 if value == 0 else max(512, min(8192, value))


def display_texture(source: Path, limit: int, *, cache_dir: Path | None = None) -> Path:
    """只生成缓存，不改模型；保持宽高比以保留原有 UV 坐标。"""
    if not limit or source.suffix.lower() != ".png":
        return source
    from PIL import Image

    stat = source.stat()
    identity = f"v1:{source.resolve()}:{stat.st_size}:{stat.st_mtime_ns}:{limit}"
    root = cache_dir or Path(tempfile.gettempdir()) / "desktop-pet" / "live2d-textures"
    cached = root / (hashlib.sha256(identity.encode()).hexdigest() + ".png")
    # 多张 8K 贴图同时解码会产生很高的启动峰值；串行生成后供后续启动复用。
    with _LOCK:
        if cached.is_file():
            return cached
        with Image.open(source) as image:
            if max(image.size) <= limit:
                return source
            image.thumbnail((limit, limit), Image.Resampling.LANCZOS)
            root.mkdir(parents=True, exist_ok=True)
            fd, name = tempfile.mkstemp(dir=root, suffix=".png")
            os.close(fd)
            temporary = Path(name)
            try:
                image.save(temporary, format="PNG")
                os.replace(temporary, cached)
            finally:
                temporary.unlink(missing_ok=True)
    return cached
