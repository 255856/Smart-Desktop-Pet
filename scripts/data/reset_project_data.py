"""离线重置桌宠运行数据。默认预览；显式 --apply 才删除。"""
from __future__ import annotations

import argparse
import csv
import io
import json
from contextlib import closing, contextmanager
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import stat
import sys
import subprocess
import tempfile
import re

import psutil
import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[2]
RUNTIME_DIRS = (
    "assets/uploads", "assets/avatars/uploads", "assets/tts_cache",
    "app/assets/tts_cache", "logs",
)
LEGACY_FILES = (
    "reminders.json", "reminders.db", "reminders.db-wal", "reminders.db-shm",
    "save.json", "save.bak.json", "memory.json", "chat_history.json", "crash.log",
)
DATA_KEEP = {"README.md", ".gitkeep", "companion_config.yaml",
    "character_selection.yaml", "foods.json", "works.json", "app_registry.json",
    "live2d_scenes", "mail.db"}


class ResetError(RuntimeError):
    pass


def _linked(path: Path) -> bool:
    # is_symlink 在 Python 3.10 上识别不了 Windows 目录联接。
    attrs = path.lstat()
    return path.is_symlink() or bool(
        getattr(attrs, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _validate_tree(path: Path, boundary: Path) -> None:
    """删除前检查整棵子树，拒绝联接、符号链接及越出允许根的路径。"""
    if not path.is_relative_to(boundary) or path == boundary:
        raise ResetError(f"拒绝清理边界外的路径：{path}")
    for part in (path, *path.parents):
        if part == boundary:
            break
        if part.exists() or part.is_symlink():
            if _linked(part):
                raise ResetError(f"请先移除符号链接或目录联接：{part}")
    if path.is_dir():
        for child in path.iterdir():
            _validate_tree(child, boundary)


def _yaml(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        value = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if not isinstance(value, dict):
            raise ValueError("配置顶层必须是映射")
        return value
    except (OSError, ValueError, yaml.YAMLError) as exc:
        # 配置解析器的异常可能带出 API key 所在行，不能直接打印它。
        raise ResetError(f"无法解析配置：{path}；请修复后重试") from exc


def _get(mapping: dict, keys: str, default: str) -> str:
    value = mapping
    for key in keys.split("."):
        value = value.get(key, {}) if isinstance(value, dict) else {}
    return str(value) if isinstance(value, (str, Path)) and value else default


def _check_config_paths(root: Path) -> Path:
    """自定义数据位置不能被静默漏掉，也不能据配置任意删除项目源码。"""
    cfg = _yaml(root / "config.yaml")
    companion = _yaml(root / "app/core/configuration/companion_config.yaml")
    override = _yaml(root / "data/companion_config.yaml")
    save_file = _get(override, "persistence.file", _get(companion, "persistence.file", "data/pet_state.json"))
    paths = [
        save_file,
        _get(cfg, "brain.memory_file", "data/memory.json"),
        _get(cfg, "brain.langchain.checkpoint_db", "data/langchain_checkpoints.db"),
    ]
    reminder = _get(cfg, "reminder.data_file", "reminders.json")
    # 与 StateManager 一致：只有裸 JSON 文件名补 data/，裸 DB 路径仍相对项目根。
    if reminder.endswith(".json") and "/" not in reminder and "\\" not in reminder:
        reminder = str(Path("data") / reminder)
    paths.append(reminder)
    for key, default in (
        ("trace.log_file", "data/companion_log.txt"),
        ("voice.output_dir", "data/voice_out"),
        ("voice.rvc.voice_lib", "data/voice_out/voice_lib"),
    ):
        paths.append(_get(override, key, _get(companion, key, default)))
    for key in ("DESKTOP_PET_DATA_DIR", "DESKTOP_PET_MEMORY_DIR"):
        if os.environ.get(key):
            paths.append(os.environ[key])
    for raw in paths:
        path = Path(os.path.abspath(root / raw))
        allowed = (root / "data", *(root / name for name in RUNTIME_DIRS))
        legacy = path.parent == root and path.name in LEGACY_FILES
        if not legacy and not any(path.is_relative_to(folder) for folder in allowed):
            raise ResetError(f"自定义数据路径不在清理范围内：{path}；请单独处理或改回默认配置")
        if path.name in DATA_KEEP and path.parent == root / "data":
            raise ResetError(f"数据路径与保留配置冲突：{path}")
    return Path(os.path.abspath(root / save_file))


def build_plan(root: Path, *, include_home_save: bool = False) -> list[Path]:
    root = root.resolve()
    if not all((root / name).is_file() for name in (
        "main.py", "app/core/configuration/config.py", "memory_sidecar/store.py",
    )):
        raise ResetError(f"不是桌宠项目根目录：{root}")
    # 父目录的联接也要先检查，不能在检查前沿着 data/ 联接读取配置。
    for name in ("data", *RUNTIME_DIRS):
        _validate_tree(root / name, root)
        if (root / name).exists() and not (root / name).is_dir():
            raise ResetError(f"运行目录被文件占用：{root / name}")
    _check_config_paths(root)
    data = root / "data"
    targets = [p for p in sorted(data.iterdir()) if p.name not in DATA_KEEP] if data.is_dir() else []
    targets.extend(root / name for name in (*RUNTIME_DIRS, *LEGACY_FILES))
    targets.extend(root.glob("crash.log.*"))
    targets = [p for p in targets if p.exists() or p.is_symlink()]
    if include_home_save:
        folder = Path.home() / ".desktop-pet"
        for name in ("save.json", "save.bak.json"):
            path = folder / name
            _validate_tree(path, Path.home())
            if path.exists():
                targets.append(path)
    for path in targets:
        _validate_tree(path, root if path.is_relative_to(root) else Path.home())
    return targets


def running_services(root: Path) -> list[str]:
    """端口检查覆盖共享服务；进程检查覆盖尚未开始监听的启动阶段。"""
    found = []
    try:
        memory_port = int(os.environ.get("DESKTOP_PET_MEMORY_SIDECAR_PORT", "8788"))
    except ValueError as exc:
        raise ResetError("记忆服务端口环境变量无效") from exc
    for port in sorted({8766, 8788, 8790, 9880, memory_port}):
        if not 0 < port < 65536:
            raise ResetError("记忆服务端口必须在 1 到 65535 之间")
        with socket.socket() as conn:
            conn.settimeout(0.2)
            if conn.connect_ex(("127.0.0.1", port)) == 0:
                found.append(f"本地服务端口 {port}")
    for process in psutil.process_iter(["pid", "name", "cmdline"]):
        if process.pid == os.getpid() or "python" not in (process.info["name"] or "").lower():
            continue
        try:
            args = process.info["cmdline"] or []
            cmd = " ".join(args).replace("\\", "/").lower()
            owned = root.as_posix().lower() in cmd or Path(process.cwd()).resolve() == root
            service = any(s in cmd for s in (
                "main.py", "app.main", "app.modules.console.dashboard", "memory_sidecar",
                "app.infra.mcp.voice_server", "app.mcp.voice_server", "api_v2.py",
            ))
            if owned and service:
                found.append(f"项目服务 PID {process.pid}")
        except psutil.NoSuchProcess:
            continue
        except psutil.AccessDenied as exc:
            raise ResetError(f"无法确认 Python 进程 {process.pid} 的用途，请先关闭它") from exc
    return found


def system_alarm_tasks() -> list[str]:
    """只读检查独立于进程的系统提醒；旧任务无项目标记，不能仅凭前缀删。"""
    if os.name != "nt":
        return []
    result = subprocess.run(["schtasks", "/query", "/fo", "CSV", "/nh"],
        capture_output=True, text=True, errors="replace", timeout=30,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode:
        raise ResetError("无法检查 Windows 系统提醒，请先确认任务计划程序可用")
    return [row[0] for row in csv.reader(io.StringIO(result.stdout)) if row and
            re.fullmatch(r"\\?desktop-pet-alarm-[0-9a-f]{12}", row[0])]


def _avatar_updates(root: Path, targets: list[Path]):
    """清理即将删除的上传头像引用，保留预设、外部引用及所有账号字段。"""
    updates = []
    for name in ("config.yaml", "settings.json"):
        path = root / name
        if not path.is_file():
            continue
        _validate_tree(path, root)
        try:
            data = _yaml(path) if name.endswith("yaml") else json.loads(path.read_text("utf-8"))
            if not isinstance(data, dict):
                raise ValueError()
        except (ValueError, OSError):
            raise ResetError(f"无法读取配置：{path}；未清理数据") from None
        changed = False
        for section in (data, data.get("chat", {})):
            if not isinstance(section, dict):
                continue
            for key in ("user_avatar_path", "bot_avatar_path"):
                value = section.get(key)
                if not isinstance(value, str) or not value:
                    continue
                source = Path(os.path.abspath(root / value))
                if any(source.is_relative_to(target) for target in targets):
                    section[key] = ""
                    changed = True
        if changed:
            body = (yaml.safe_dump(data, allow_unicode=True, sort_keys=False)
                    if name.endswith("yaml") else json.dumps(data, ensure_ascii=False, indent=2))
            updates.append((path, body))
    return updates


def _write_without_backup(path: Path, body: str):
    fd, temporary = tempfile.mkstemp(prefix=".reset-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(body)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _reset_mail(path: Path, *, apply: bool = False) -> None:
    """邮箱账号与缓存共库：保留连接和密文授权码，清空内容及同步游标。"""
    if not path.is_file():
        return
    try:
        mode = "rw" if apply else "ro"
        with closing(sqlite3.connect(path.as_uri() + f"?mode={mode}", uri=True, timeout=2)) as conn:
            tables = [row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
            columns = {row[1] for row in conn.execute('PRAGMA table_info("account")')}
            if "account" in tables and not {"slot", "config", "secret", "validity", "cursor", "initialized"} <= columns:
                raise ResetError("邮箱账号表结构无法识别，未清理数据")
            if not apply:
                if "account" in tables:
                    conn.execute("SELECT slot,config,secret FROM account").fetchall()
                return
            accounts = conn.execute("SELECT slot,config,secret FROM account ORDER BY slot").fetchall() if columns else []
            conn.execute("PRAGMA secure_delete=ON")
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                for table in tables:
                    if table != "account":
                        quoted = table.replace('"', '""')
                        conn.execute(f'DELETE FROM "{quoted}"')
                if columns:
                    conn.execute("UPDATE account SET validity='',cursor=0,initialized=0")
                    if conn.execute("SELECT slot,config,secret FROM account ORDER BY slot").fetchall() != accounts:
                        raise ResetError("邮箱账号保留校验失败，已回滚邮箱清理")
            conn.execute("VACUUM")
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    except sqlite3.Error:
        raise ResetError("无法重置邮箱缓存，请确认数据库完整且没有进程占用；账号未导出") from None


@contextmanager
def _exclusive_reset(root: Path):
    # 与桌宠启动复用同一把 OS 锁，防止清理期间桌宠重新启动。
    from app.core.platform.single_instance import SingleInstance

    guard = SingleInstance(root)
    if not guard.acquire():
        raise ResetError("桌宠或另一个重置脚本仍在运行，请先退出")
    try:
        yield
    finally:
        guard.close()


def reset_data(root: Path, *, apply: bool = False, include_home_save: bool = False) -> list[Path]:
    root = root.resolve()
    targets = build_plan(root, include_home_save=include_home_save)
    if apply:
        with _exclusive_reset(root):
            active = running_services(root)
            if active:
                raise ResetError("请先退出桌宠并停止后台服务：" + "、".join(active))
            alarms = system_alarm_tasks()
            if alarms:
                raise ResetError("仍有系统提醒任务，请按提醒记录核实并取消后重试：" + "、".join(alarms))
            # 持锁后重建清单，所有预检通过后再开始删除。
            targets = build_plan(root, include_home_save=include_home_save)
            save_parent = _check_config_paths(root).parent
            updates = _avatar_updates(root, targets)
            _reset_mail(root / "data/mail.db", apply=True)
            for path, body in updates:
                _write_without_backup(path, body)
            for path in targets:
                boundary = root if path.is_relative_to(root) else Path.home()
                _validate_tree(path, boundary)
                if path.is_dir():
                    shutil.rmtree(path)
                else:
                    path.unlink(missing_ok=True)
            # SaveStore 仅在父目录已存在时使用项目存档，避免回退到旧家目录存档。
            (root / "data").mkdir(exist_ok=True)
            save_parent.mkdir(parents=True, exist_ok=True)
    else:
        _reset_mail(root / "data/mail.db")
    return targets


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="实际删除运行数据；默认只预览")
    parser.add_argument("--include-home-save", action="store_true", help="同时清理 ~/.desktop-pet 的旧存档及备份")
    args = parser.parse_args(argv)
    try:
        targets = reset_data(PROJECT_ROOT, apply=args.apply, include_home_save=args.include_home_save)
    except (ResetError, OSError) as exc:
        print(f"重置未完成：{exc}", file=sys.stderr)
        return 1
    print("已删除以下运行数据：" if args.apply else "预览：以下运行数据将在 --apply 时删除：")
    for path in targets:
        print(f"  {path}")
    print(f"共 {len(targets)} 项。配置、角色、模型和预设素材保留。")
    if (PROJECT_ROOT / "data/mail.db").is_file():
        print("邮箱数据库：清空邮件、发件记录和同步进度，保留账号与加密授权码。")
    if not args.apply:
        print("未删除任何数据。执行前请自行备份需要保留的聊天、邮件、记忆及作品。")
    else:
        print("重置完成。运行 python main.py 创建全新的桌宠数据。")
    return 0


if __name__ == "__main__":
    sys.path.insert(0, str(PROJECT_ROOT))
    raise SystemExit(main())
