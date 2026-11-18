import pytest

from app.core.persistence.recovery import backup_file, restore_file
from memory_sidecar.store import MemoryStore


def test_file_backup_restores_exact_content_and_rejects_escape(tmp_path):
    path = tmp_path / "settings.yaml"
    path.write_bytes(b"original\r\n")
    backup = backup_file(path)
    path.write_bytes(b"changed")
    restore_file(path, backup.name)
    assert path.read_bytes() == b"original\r\n"
    with pytest.raises(ValueError):
        restore_file(path, "../secret")


def test_memory_delete_restore_and_conflict(tmp_path):
    store = MemoryStore(str(tmp_path), use_vector=False, use_bm25=False)
    store.upsert([{"id": "one", "text": "kept fact", "kind": "fact", "key": "test"}])
    assert store.delete(["one"]) == 1
    token = store.last_delete_recovery
    assert store.restore_deleted(token) == 1
    assert store.list_cards()[0]["id"] == "one"
    with pytest.raises(ValueError, match="已存在"):
        store.restore_deleted(token)


def test_failed_memory_backup_keeps_memory(tmp_path, monkeypatch):
    store = MemoryStore(str(tmp_path), use_vector=False, use_bm25=False)
    store.upsert([{"id": "one", "text": "kept fact"}])
    def fail(_cards):
        raise OSError("disk full")
    monkeypatch.setattr(store, "_save_deleted", fail)
    with pytest.raises(OSError):
        store.delete(["one"])
    assert store.list_cards()[0]["id"] == "one"
