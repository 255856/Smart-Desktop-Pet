"""Private recovery copies for user-initiated edits."""
import os
from pathlib import Path
import shutil
import tempfile
import time
import uuid


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """同目录独占临时文件，写入成功后替换目标。"""
    import os
    import tempfile
    fd, name = tempfile.mkstemp(prefix=".restore-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def backup_file(path: Path) -> Path | None:
    path = Path(path)
    if not path.is_file():
        return None
    directory = path.parent / ".pet-backups"
    directory.mkdir(mode=0o700, exist_ok=True)
    if directory.is_symlink() or directory.resolve().parent != path.parent.resolve():
        raise OSError("备份目录不能是外部链接")
    target = directory / f"{path.name}.{time.time_ns()}.{uuid.uuid4().hex[:8]}.bak"
    with path.open("rb") as source, target.open("xb") as dest:
        shutil.copyfileobj(source, dest)
        dest.flush()
        os.fsync(dest.fileno())
    shutil.copymode(path, target)
    return target


def restore_file(path: Path, backup_id: str) -> None:
    path = Path(path)
    directory = path.parent / ".pet-backups"
    if Path(backup_id).name != backup_id or not backup_id.startswith(path.name + ".") or not backup_id.endswith(".bak"):
        raise ValueError("无效的恢复副本")
    source = directory / backup_id
    if source.is_symlink() or source.resolve().parent != directory.resolve():
        raise ValueError("恢复副本越界")
    backup_file(path)
    fd, temporary = tempfile.mkstemp(prefix=".restore-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as dest, source.open("rb") as original:
            shutil.copyfileobj(original, dest)
            dest.flush()
            os.fsync(dest.fileno())
        shutil.copymode(source, temporary)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)
