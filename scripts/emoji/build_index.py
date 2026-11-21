"""仅为 dafeiyu-512 的 001～100 GIF 建立映射，保留手工标签，不扫描其它素材。"""

from __future__ import annotations
import argparse
import json
from pathlib import Path
import re
from PIL import Image


def build(root: Path, *, number_files=False) -> dict:
    root = root.resolve()
    pack = root / "dafeiyu-512"
    index = root / "index.json"
    previous = json.loads(index.read_text("utf-8")) if index.exists() else {}
    old = {item["id"]: item for item in previous.get("items", [])}
    meanings = {}
    readme = root / "README.md"
    if readme.exists():
        for match in re.finditer(
            r"^\|(\d+)\|\[([^\]]+)\]\([^)]*\)\|([^|]+)\|([^|]+)\|", readme.read_text("utf-8"), re.M
        ):
            meanings[match[1].zfill(3)] = (match[2], match[3])
    plan = []
    seen = set()
    for source in sorted(pack.glob("*.gif")):
        match = re.match(r"^(\d{3})(?:-|$)", source.stem)
        if not match or not 1 <= int(match[1]) <= 100 or source.is_symlink():
            continue
        sid = match[1]
        if sid in seen:
            raise ValueError(f"编号 {sid} 有多个 GIF，请先确认保留哪一个文件")
        seen.add(sid)
        target = pack / f"{sid}.gif" if number_files else source
        if not source.resolve().is_relative_to(root) or not target.resolve().is_relative_to(root):
            raise ValueError("素材路径越过指定根目录")
        if source != target and target.exists():
            raise FileExistsError(target)
        with Image.open(source) as image:
            animated = bool(getattr(image, "is_animated", False))
            width, height = image.size
        entry = dict(old.get(sid, {}))
        meaning = meanings.get(sid, ("", ""))
        entry = {
            "label": meaning[0],
            "description": meaning[1],
            "keywords": [meaning[0]] if meaning[0] else [],
            "character": "大肥鱼",
            "enabled": bool(meaning[0]),
            "source": source.relative_to(root).as_posix(),
            **entry,
            "id": sid,
            "path": target.relative_to(root).as_posix(),
            "kind": "animated" if animated else "static",
            "width": width,
            "height": height,
        }
        plan.append((source, target, entry))
    # 完成整个编号集合的冲突检查后，才重命名这套 GIF；其它目录不触碰。
    for source, target, _ in plan:
        if source != target:
            source.rename(target)
    retained = [
        item
        for item in previous.get("items", [])
        if not str(item.get("path", "")).startswith("dafeiyu-512/")
    ]
    data = {"version": 1, "items": [entry for _, _, entry in plan] + retained}
    temporary = index.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(index)
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root", type=Path, default=Path(__file__).resolve().parents[2] / "assets/Emoji"
    )
    parser.add_argument(
        "--number-files", action="store_true", help="仅将这套 GIF 改成 001.gif～100.gif"
    )
    args = parser.parse_args()
    data = build(args.root, number_files=args.number_files)
    print(
        json.dumps(
            {
                "indexed": len(data["items"]),
                "enabled": sum(bool(i.get("enabled")) for i in data["items"]),
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
