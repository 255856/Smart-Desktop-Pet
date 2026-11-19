"""重置只在临时项目中验证，绝不执行工作区数据清理。"""
from pathlib import Path
from contextlib import closing
import sqlite3

import pytest

from scripts.data import reset_project_data as reset


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / "pet"
    for name in ("main.py", "app/core/configuration/config.py", "memory_sidecar/store.py"):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    (root / "data").mkdir()
    monkeypatch.delenv("DESKTOP_PET_DATA_DIR", raising=False)
    monkeypatch.delenv("DESKTOP_PET_MEMORY_DIR", raising=False)
    monkeypatch.setattr(reset, "running_services", lambda root: [])
    monkeypatch.setattr(reset, "system_alarm_tasks", lambda: [])
    return root


def put(root, name, text="user data"):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_preview_keeps_data_and_config(project):
    old = put(project, "data/pet_state.json")
    config = put(project, "config.yaml", "llm:\n  api_key: private\n")
    assert old in reset.reset_data(project)
    assert old.read_text() == "user data"
    assert "private" in config.read_text()


def test_reset_removes_databases_indexes_legacy_and_generated_files(project):
    db = project / "data/chat_history.db"
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("CREATE TABLE messages (content TEXT)")
        conn.execute("INSERT INTO messages VALUES ('test pollution')")
    removed = [db] + [put(project, name) for name in (
        "data/chat_history.json", "data/traces.db-wal", "data/traces.db-shm",
        "data/memory_sidecar/cards.json", "data/memory_sidecar/chroma/index.bin",
        "data/langchain_checkpoints.db.bak", "data/pet_state.bak.json",
        "data/backups/old.zip", "data/voice_out/song.wav", "data/avatars/user.png",
        "assets/uploads/photo.png", "assets/avatars/uploads/avatar.png",
        "assets/tts_cache/voice.wav", "app/assets/tts_cache/voice.wav",
        "logs/pet.log", "reminders.json", "reminders.db", "save.bak.json", "crash.log.1",
    )]
    kept = [put(project, name, text) for name, text in (
        ("config.yaml", "llm: {api_key: private}"), ("settings.json", '{"account": "private"}'),
        ("mcp_servers.yaml", "private"), (".env", "private"),
        ("data/companion_config.yaml", "voice: {auto_read: false}"),
        ("data/character_selection.yaml", "character_file: characters/custom.yaml"),
        ("data/foods.json", '{"items": []}'), ("data/works.json", '{"jobs": []}'),
        ("data/live2d_scenes/custom.json", "{}"), ("data/app_registry.json", "{}"),
        ("data/README.md", "data guide"), ("characters/custom.yaml", "persona"),
        ("assets/avatars/presets/avatar.png", "preset"),
        ("models/voice.pth", "weights"), ("voice/ref.wav", "sample"),
        ("GPT-SoVITS-v2pro-20250604-nvidia50/model.pth", "weights"),
    )]
    reset.reset_data(project, apply=True)
    assert all(not path.exists() for path in removed)
    assert all(path.is_file() for path in kept)
    assert (project / "data").is_dir()
    assert reset.reset_data(project, apply=True) == []


def test_reset_preserves_encrypted_mail_account_and_clears_cached_content(project):
    db = project / "data/mail.db"
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.executescript("""
            CREATE TABLE account(slot INTEGER PRIMARY KEY, config TEXT, secret BLOB,
                validity TEXT, cursor INTEGER, initialized INTEGER);
            CREATE TABLE messages(id TEXT, raw BLOB);
            CREATE TABLE outbox(id TEXT, body TEXT);
            CREATE TABLE mail_notification_pending(message_id TEXT);
        """)
        conn.execute("INSERT INTO account VALUES(1,?,?, 'old',86,1)", ('{"address":"private"}', b'ciphertext'))
        for table in ("messages", "outbox", "mail_notification_pending"):
            conn.execute(f"INSERT INTO {table}(id) VALUES('old')" if table != "mail_notification_pending"
                         else "INSERT INTO mail_notification_pending VALUES('old')")
    before = db.read_bytes()
    reset.reset_data(project)
    assert db.read_bytes() == before
    for _ in range(2):
        reset.reset_data(project, apply=True)
        with closing(sqlite3.connect(db)) as conn:
            assert conn.execute("SELECT * FROM account").fetchall() == [(1, '{"address":"private"}', b'ciphertext', '', 0, 0)]
            for table in ("messages", "outbox", "mail_notification_pending"):
                assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone() == (0,)
    assert not list(project.rglob("*.bak*"))


def test_unreadable_mail_aborts_before_other_data_deletion(project):
    old = put(project, "data/old.db")
    mail = put(project, "data/mail.db", "invalid database")
    with pytest.raises(reset.ResetError, match="邮箱"):
        reset.reset_data(project, apply=True)
    assert old.exists() and mail.read_text() == "invalid database"


def test_active_service_aborts_before_deleting_anything(project, monkeypatch):
    old = put(project, "data/old.db")
    monkeypatch.setattr(reset, "running_services", lambda root: ["本地服务端口 8788"])
    with pytest.raises(reset.ResetError, match="8788"):
        reset.reset_data(project, apply=True)
    assert old.exists()


def test_pending_system_alarm_aborts_before_deleting(project, monkeypatch):
    old = put(project, "data/old.db")
    monkeypatch.setattr(reset, "system_alarm_tasks", lambda: ["desktop-pet-alarm-0123456789ab"])
    with pytest.raises(reset.ResetError, match="系统提醒"):
        reset.reset_data(project, apply=True)
    assert old.exists()


def test_reset_clears_uploaded_avatar_references_without_losing_accounts(project):
    import json
    import yaml
    upload = put(project, "assets/avatars/uploads/old.png")
    config = put(project, "config.yaml", yaml.safe_dump({
        "llm": {"api_key": "secret"}, "unknown": {"token": "keep"},
        "chat": {"bot_avatar_path": str(upload), "user_avatar_path": "assets/avatars/presets/user.png"}}))
    settings = put(project, "settings.json", json.dumps({"bot_avatar_path": str(upload), "mail": {"password": "keep"}}))
    before = config.read_bytes()
    reset.reset_data(project)
    assert config.read_bytes() == before
    reset.reset_data(project, apply=True)
    values = yaml.safe_load(config.read_text("utf-8"))
    assert values["llm"]["api_key"] == "secret" and values["unknown"]["token"] == "keep"
    assert values["chat"] == {"bot_avatar_path": "", "user_avatar_path": "assets/avatars/presets/user.png"}
    assert json.loads(settings.read_text("utf-8")) == {"bot_avatar_path": "", "mail": {"password": "keep"}}
    assert not list(project.glob(".reset-*")) and not (project / "settings.bak.json").exists()


def test_desktop_instance_lock_blocks_reset(project):
    from app.core.platform.single_instance import SingleInstance

    old = put(project, "data/old.db")
    guard = SingleInstance(project)
    assert guard.acquire()
    try:
        with pytest.raises(reset.ResetError, match="仍在运行"):
            reset.reset_data(project, apply=True)
        assert old.exists()
    finally:
        guard.close()


@pytest.mark.parametrize("location", ["config", "environment"])
def test_external_configured_path_requires_manual_handling(project, monkeypatch, location):
    old = put(project, "data/old.db")
    outside = put(project.parent, "outside/cards.json")
    if location == "config":
        put(project, "config.yaml", f"brain:\n  memory_file: {outside.as_posix()}\n")
    else:
        monkeypatch.setenv("DESKTOP_PET_MEMORY_DIR", str(outside.parent))
    with pytest.raises(reset.ResetError, match="自定义数据路径"):
        reset.reset_data(project, apply=True)
    assert old.exists() and outside.exists()


def test_junction_is_rejected_before_any_deletion(project):
    import os

    old = put(project, "data/aaa.db")
    outside = put(project.parent, "outside/valuable.txt")
    link = project / "data" / "zzz-link"
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(outside.parent), str(link))
    else:
        link.symlink_to(outside.parent, target_is_directory=True)
    try:
        with pytest.raises(reset.ResetError, match="符号链接或目录联接"):
            reset.reset_data(project, apply=True)
        assert old.exists() and outside.exists()
    finally:
        if os.name == "nt":
            link.rmdir()
        else:
            link.unlink()


def test_home_save_requires_explicit_option(project, tmp_path, monkeypatch):
    home = tmp_path / "home"
    old = put(home, ".desktop-pet/save.json")
    backup = put(home, ".desktop-pet/save.bak.json")
    unrelated = put(home, ".desktop-pet/other.txt")
    monkeypatch.setattr(Path, "home", lambda: home)
    reset.reset_data(project, apply=True)
    assert old.exists() and backup.exists()
    reset.reset_data(project, apply=True, include_home_save=True)
    assert not old.exists() and not backup.exists()
    assert unrelated.exists()


@pytest.mark.parametrize("save_file", ["data/pet_state.json", "data/nested/pet.json"])
def test_save_parent_is_created_to_prevent_home_fallback(project, save_file):
    put(project, "app/core/configuration/companion_config.yaml", f"persistence:\n  file: {save_file}\n")
    (project / "data").rmdir()
    reset.reset_data(project, apply=True)
    assert (project / "data").is_dir()
    assert (project / save_file).parent.is_dir()


def test_invalid_config_error_does_not_print_secrets(project):
    put(project, "config.yaml", "llm:\n  api_key: [DO_NOT_PRINT_SECRET")
    with pytest.raises(reset.ResetError) as error:
        reset.reset_data(project, apply=True)
    assert "DO_NOT_PRINT_SECRET" not in str(error.value)


@pytest.mark.parametrize("name", ["reminders.db", "custom.db"])
def test_bare_sqlite_reminder_path_matches_application_resolution(project, name):
    old = put(project, name)
    put(project, "config.yaml", f"reminder:\n  data_file: {name}\n")
    if name == "reminders.db":
        reset.reset_data(project, apply=True)
        assert not old.exists()
    else:
        with pytest.raises(reset.ResetError, match="自定义数据路径"):
            reset.reset_data(project, apply=True)
        assert old.exists()


def test_cli_preview_is_default(project, monkeypatch, capsys):
    old = put(project, "data/old.db")
    monkeypatch.setattr(reset, "PROJECT_ROOT", project)
    assert reset.main([]) == 0
    assert "未删除任何数据" in capsys.readouterr().out
    assert old.exists()


def test_default_test_saves_and_uploads_are_outside_user_project(qapp):
    from types import SimpleNamespace

    from app.core.persistence.save import SaveStore
    from app.ui.chat_window import ChatWindow
    from app.agents.tools import _multimodal

    store = SaveStore(autosave_seconds=0)
    assert not store.path.is_relative_to(reset.PROJECT_ROOT)
    window = SimpleNamespace(_UPLOAD_DIR_NAME="uploads")
    assert not ChatWindow._uploads_dir(window).is_relative_to(reset.PROJECT_ROOT)
    assert not _multimodal._uploads_dir().is_relative_to(reset.PROJECT_ROOT)


@pytest.mark.parametrize("listening", [False, True])
def test_service_detection_covers_ports_and_pre_listening_processes(tmp_path, monkeypatch, listening):
    from types import SimpleNamespace

    root = tmp_path / "pet"
    root.mkdir()
    process = SimpleNamespace(
        pid=987654,
        info={"name": "python.exe", "cmdline": ["python", "-m", "memory_sidecar", "serve"]},
        cwd=lambda: str(root),
    )
    monkeypatch.setattr(reset.psutil, "process_iter", lambda fields: [process])
    monkeypatch.setattr(reset.socket.socket, "connect_ex", lambda self, address: 0 if listening else 1)
    found = reset.running_services(root)
    assert "项目服务 PID 987654" in found
    assert ("本地服务端口 8788" in found) == listening
