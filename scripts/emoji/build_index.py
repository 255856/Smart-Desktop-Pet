"""维护大肥鱼 001～100 的精简映射；可将旧目录迁入“动态”，不扫描其它素材。"""

from __future__ import annotations
import argparse
import json
from pathlib import Path
import re


def build(root: Path, *, number_files=False) -> dict:
    root = root.resolve()
    legacy = root / "dafeiyu-512"
    animated, static = root / "动态", root / "静态"
    for folder in (legacy, animated, static):
        if not folder.resolve().is_relative_to(root):
            raise ValueError("素材目录越过指定根目录")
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
    for source in sorted([*legacy.glob("*.gif"), *animated.glob("*.gif")]):
        match = re.match(r"^(\d{3})(?:-|$)", source.stem)
        if not match or not 1 <= int(match[1]) <= 100 or source.is_symlink():
            continue
        sid = match[1]
        if sid in seen:
            raise ValueError(f"编号 {sid} 有多个 GIF，请先确认保留哪一个文件")
        seen.add(sid)
        target = animated / f"{sid}.gif" if number_files else source
        if not source.resolve().is_relative_to(root) or not target.resolve().is_relative_to(root):
            raise ValueError("素材路径越过指定根目录")
        if source != target and target.exists():
            raise FileExistsError(target)
        previous_entry = old.get(sid, {})
        meaning = meanings.get(sid, ("", ""))
        entry = {
            "id": sid,
            "path": target.relative_to(root).as_posix(),
            "label": previous_entry.get("label", meaning[0]),
            "keywords": previous_entry.get("keywords", [meaning[0]] if meaning[0] else []),
            "character": previous_entry.get("character", "大肥鱼"),
        }
        # 与名称重复的说明没有维护价值，独立补充的描述和禁用意图不能丢。
        description = previous_entry.get("description", meaning[1] if sid not in old else "")
        if description and description != entry["label"]:
            entry["description"] = description
        if previous_entry.get("enabled", True) is not True:
            entry["enabled"] = False
        plan.append((source, target, entry))
    # 许可说明随这套素材迁移，不能在改目录时丢掉。
    notice = legacy / "来源与许可说明.txt"
    notice_target = animated / notice.name
    if number_files and notice.exists():
        if not notice.resolve().is_relative_to(root) or notice_target.exists():
            raise ValueError("许可说明路径无效或目标已存在，请先检查")
    # 所有目标都检查完才移动；其它素材目录不触碰。
    animated.mkdir(exist_ok=True)
    static.mkdir(exist_ok=True)
    for source, target, _ in plan:
        if source != target:
            source.rename(target)
    if number_files and notice.exists():
        notice.rename(notice_target)
    if legacy.is_dir() and not any(legacy.iterdir()):
        legacy.rmdir()
    retained = [item for item in previous.get("items", []) if item.get("id") not in seen]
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
        "--number-files",
        action="store_true",
        help="仅将这套 GIF 迁入动态目录，命名为 001.gif～100.gif",
    )
    args = parser.parse_args()
    data = build(args.root, number_files=args.number_files)
    print(
        json.dumps(
            {
                "indexed": len(data["items"]),
                "enabled": sum(
                    i.get("enabled", True) is True
                    and bool(i.get("label") or i.get("description") or i.get("keywords"))
                    for i in data["items"]
                ),
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
