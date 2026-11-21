"""本地表情包语义索引；只检索已标注素材，未命中时不随机兜底。"""

from __future__ import annotations
import base64
from dataclasses import asdict, dataclass
import json
from pathlib import Path
import re
from app.core.paths import app_root

STICKER_TOOL_NAME = "send_sticker"
MAX_INLINE_BYTES = 4 * 1024 * 1024
EMOTION_LABELS = {
    "happy": "开心",
    "sad": "难过",
    "anger": "生气",
    "fear": "害怕",
    "doubt": "疑惑",
    "pride": "得意",
    "shy": "害羞",
    "surprise": "惊讶",
}
EMOTION_ALIASES = {
    **{k: k for k in EMOTION_LABELS},
    **{v: k for k, v in EMOTION_LABELS.items()},
    "angry": "anger",
    "scared": "fear",
    "proud": "pride",
    "surprised": "surprise",
    "love": "shy",
    "cheer": "happy",
    "joy": "happy",
    "sadness": "sad",
    "cry": "sad",
    "afraid": "fear",
    "shock": "surprise",
    "amazed": "surprise",
    "doubtful": "doubt",
    "suspicious": "doubt",
    "embarrassed": "shy",
    "高兴": "happy",
    "伤心": "sad",
    "不开心": "sad",
    "怀疑": "doubt",
}
SYNONYMS = {
    "happy": ["开心", "高兴", "哈哈", "笑死"],
    "sad": ["难过", "伤心", "委屈", "抱抱", "别难过"],
    "anger": ["生气", "红温"],
    "fear": ["害怕"],
    "doubt": ["疑惑", "问号", "真的假的"],
    "pride": ["得意", "拿捏", "点赞"],
    "shy": ["害羞", "喜欢", "爱你", "贴贴"],
    "surprise": ["震惊", "惊讶"],
    "谢谢": ["谢谢", "感谢"],
    "加油": ["加油", "鼓励", "你可以"],
    "晚安": ["晚安", "睡觉", "好梦"],
    "早安": ["早安", "早上好"],
    "辛苦了": ["辛苦了", "辛苦啦"],
    "抱抱": ["抱抱", "安慰", "别难过"],
}


def emoji_root() -> Path:
    return app_root() / "assets" / "Emoji"


@dataclass(frozen=True)
class Sticker:
    id: str
    emotion: str
    label: str
    file: Path
    frames: tuple[Path, ...] = ()
    description: str = ""
    keywords: tuple[str, ...] = ()
    kind: str = "static"
    character: str = ""

    def to_dict(self):
        return {**asdict(self), "file": str(self.file), "frames": [str(p) for p in self.frames]}


def build_catalogue(root=None):
    base = Path(root) if root is not None else emoji_root()
    try:
        raw = json.loads((base / "index.json").read_text("utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict) or not isinstance(raw.get("items"), list):
        return {}
    result = {}
    for item in raw.get("items", []):
        if not isinstance(item, dict) or item.get("enabled", True) is not True:
            continue
        sid, relative = str(item.get("id", "")), str(item.get("path", ""))
        if not re.fullmatch(r"[A-Za-z0-9_]+", sid) or not relative or Path(relative).is_absolute():
            continue
        path = (base / relative).resolve()
        if not path.is_relative_to(base.resolve()) or not path.is_file():
            continue
        if path.suffix.lower() not in {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}:
            continue
        label, description = str(item.get("label", "")), str(item.get("description", ""))
        tags = item.get("keywords", [])
        keywords = tuple(k for k in tags if isinstance(k, str)) if isinstance(tags, list) else ()
        if not label and not description and not keywords:
            continue
        # 分类属于素材目录，不要求每条映射重复填写；旧索引仍可显式指定。
        folder = Path(relative).parts[0]
        default_kind = "animated" if folder == "动态" or path.suffix.lower() == ".gif" else "static"
        if folder == "静态":
            default_kind = "static"
        result[sid.lower()] = Sticker(
            sid.lower(),
            normalize_emotion(str(item.get("emotion", ""))),
            label,
            path,
            description=description,
            keywords=keywords,
            kind=str(item.get("kind", default_kind)),
            character=str(item.get("character", "")),
        )
    return result


_CATALOGUE_CACHE = {}


def catalogue(root=None):
    base = Path(root) if root is not None else emoji_root()
    key = str(base.resolve())
    try:
        stamp = (base / "index.json").stat().st_mtime_ns
    except OSError:
        stamp = 0
    cached = _CATALOGUE_CACHE.get(key)
    if cached is None or cached[0] != stamp:
        cached = (stamp, build_catalogue(base))
        _CATALOGUE_CACHE[key] = cached
    return cached[1]


def normalize_emotion(value):
    return EMOTION_ALIASES.get(str(value or "").lower().replace("emotion_", ""), "")


def get_sticker(sticker_id, root=None):
    return catalogue(root).get(str(sticker_id).strip().lower())


def search_stickers(query, *, root=None, limit=5, exclude=()):
    query = str(query or "").strip().lower()
    if not query:
        return []
    words = set(re.findall(r"[a-z]{2,}|[\u4e00-\u9fff]{2,}", query))
    for key, aliases in SYNONYMS.items():
        if key in query or any(a in query for a in aliases):
            words.update(aliases)
    ranked = []
    for sticker in catalogue(root).values():
        if sticker.id in exclude or not sticker.file.is_file():
            continue
        terms = [sticker.label, *sticker.keywords]
        score = sum(
            4 if term.lower() in query else 2 if any(w in term.lower() for w in words) else 0
            for term in terms
            if len(term) >= 2
        )
        score += int(any(w in sticker.description.lower() for w in words))
        if score:
            ranked.append((score, sticker.character == "大肥鱼", sticker.id, sticker))
    ranked.sort(key=lambda row: (-row[0], -row[1], row[2]))
    return [row[3] for row in ranked[:limit]]


def pick_sticker(sticker_id="", emotion="", root=None, rotate=True, query="", exclude=()):
    if sticker_id:
        return get_sticker(sticker_id, root)
    pool = search_stickers(query or emotion, root=root, exclude=exclude)
    if not pool:
        return None
    return pool[0]


def catalogue_digest(root=None):
    return f"本地已标注 {len(catalogue(root))} 张；使用 query 描述当前含义进行检索，无匹配不发送。"


def emotion_list(root=None):
    return sorted({s.emotion for s in catalogue(root).values() if s.emotion})


STICKER_MARKER_RE = re.compile(r"\[sticker:([A-Za-z0-9_]+)\]")


def sticker_marker(sid):
    return f"[sticker:{sid}]"


def parse_sticker_marker(result):
    match = STICKER_MARKER_RE.search(result or "")
    return match[1] if match else ""


def resolve_sticker_artifact(name, args, result, root=None):
    if name != STICKER_TOOL_NAME:
        return {}
    sid = parse_sticker_marker(result)
    sticker = get_sticker(sid, root) if sid else None
    if sticker is None:
        return {}
    return {**sticker.to_dict(), "path": str(sticker.file), "exists": sticker.file.is_file()}


_DATA_URL_CACHE = {}


def sticker_data_url(path):
    path = Path(path)
    try:
        stat = path.stat()
        if stat.st_size <= 0 or stat.st_size > MAX_INLINE_BYTES:
            return ""
        key = (str(path), stat.st_mtime_ns, stat.st_size)
        if key not in _DATA_URL_CACHE:
            import mimetypes

            mime = mimetypes.guess_type(path.name)[0] or "image/png"
            if len(_DATA_URL_CACHE) >= 16:
                _DATA_URL_CACHE.clear()
            _DATA_URL_CACHE[key] = (
                f"data:{mime};base64," + base64.b64encode(path.read_bytes()).decode()
            )
        return _DATA_URL_CACHE[key]
    except OSError:
        return ""
