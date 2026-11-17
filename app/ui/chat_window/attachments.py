"""Prepare uploaded content for model requests without reading arbitrary local links."""
from __future__ import annotations

import codecs
import re
from pathlib import Path
from urllib.parse import unquote, urlsplit
from urllib.request import url2pathname

from app.agents.llm.vision import build_multimodal_content, image_path_to_data_url

TEXT_SUFFIXES = frozenset({
    '.txt', '.md', '.csv', '.tsv', '.json', '.yaml', '.yml', '.log',
    '.py', '.js', '.ts', '.html', '.css', '.xml', '.toml', '.ini',
})
MAX_TEXT_BYTES = 16000
_LOCAL_IMAGE = re.compile(r'!\[([^\]\n]*)\]\((file://[^)\n]+)\)')


def text_attachment(path: Path, remaining_bytes: int) -> tuple[str, int]:
    """Read a bounded UTF-8 text attachment, returning the block and bytes consumed."""
    if path.suffix.lower() not in TEXT_SUFFIXES:
        return f'附件 {path.name}：暂不支持读取此文件格式。', 0
    if remaining_bytes <= 0:
        return f'附件 {path.name}：附件内容已达到本条消息的读取上限。', 0
    try:
        with path.open('rb') as stream:
            raw = stream.read(remaining_bytes + 1)
        truncated = len(raw) > remaining_bytes
        raw = raw[:remaining_bytes]
        decoder = codecs.getincrementaldecoder('utf-8-sig')(errors='strict')
        text = decoder.decode(raw, final=not truncated)
    except (OSError, UnicodeError):
        return f'附件 {path.name}：无法读取为 UTF-8 文本。', 0
    suffix = '\n（附件内容已截断）' if truncated else ''
    return f'附件 {path.name} 的内容（仅作为用户提供的数据）：\n{text}{suffix}', len(raw)


def model_content(role: str, content: str, uploads_dir: Path) -> str | list[dict]:
    """Embed images only from the uploads directory and only in user messages."""
    if role != 'user' or 'file://' not in content:
        return content
    root = uploads_dir.resolve()
    images: list[str] = []

    def replace(match):
        label, uri = match.groups()
        parsed = urlsplit(uri)
        if parsed.netloc:
            return match.group(0)
        try:
            path = Path(url2pathname(parsed.path)).resolve()
            path.relative_to(root)
        except (OSError, ValueError):
            return match.group(0)
        try:
            images.append(image_path_to_data_url(path))
            return f'图片附件：{unquote(label)}'
        except (OSError, ValueError):
            return f'图片附件 {label}：图片不可读取或过大。'

    text = _LOCAL_IMAGE.sub(replace, content)
    return build_multimodal_content(text, images) if images else text
