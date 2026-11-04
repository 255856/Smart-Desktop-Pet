import json
import threading
from pathlib import Path

import httpx
import pytest

from memory_sidecar import store as store_mod
from memory_sidecar.server import MemorySidecarServer
from memory_sidecar.store import MemoryStore


@pytest.fixture
def store(tmp_path):
    instance = MemoryStore(
        tmp_path, use_vector=False, use_bm25=False, use_rerank=False,
        prewarm=False, rerank_model="test",
    )
    instance.upsert([{"id": "old", "text": "original memory"}])
    yield instance
    instance.close()


def test_concurrent_snapshot_cannot_overwrite_a_new_card(store, monkeypatch):
    snapshot_ready = threading.Event()
    release_snapshot = threading.Event()
    writer_done = threading.Event()
    errors = []
    original_replace = store_mod.os.replace

    def delayed_replace(source, destination):
        if threading.current_thread().name == "old-snapshot":
            snapshot_ready.set()
            if not release_snapshot.wait(5):
                raise TimeoutError("snapshot was not released")
        return original_replace(source, destination)

    def save_snapshot():
        try:
            store._save()
        except Exception as error:
            errors.append(error)

    def write_new_card():
        try:
            store.upsert([{"id": "new", "text": "new memory"}])
        except Exception as error:
            errors.append(error)
        finally:
            writer_done.set()

    monkeypatch.setattr(store_mod.os, "replace", delayed_replace)
    snapshot = threading.Thread(target=save_snapshot, name="old-snapshot")
    writer = threading.Thread(target=write_new_card)
    snapshot.start()
    try:
        assert snapshot_ready.wait(5)
        writer.start()
        writer_done.wait(0.2)
    finally:
        release_snapshot.set()
        snapshot.join(5)
        if writer.ident is not None:
            writer.join(5)

    assert not snapshot.is_alive()
    assert not writer.is_alive()
    assert not errors
    with open(store.cards_path, encoding="utf-8") as saved:
        assert {card["id"] for card in json.load(saved)} == {"old", "new"}


@pytest.mark.parametrize("operation", ["upsert", "delete", "supersede"])
def test_failed_commit_preserves_memory_and_disk(store, monkeypatch, operation):
    previous = Path(store.cards_path).read_bytes()
    previous_cards = json.dumps(store._cards, sort_keys=True)
    previous_generation = store._cards_gen
    original_replace = store_mod.os.replace

    def fail_replace(*args):
        raise OSError("simulated disk failure")

    monkeypatch.setattr(store_mod.os, "replace", fail_replace)
    with pytest.raises(OSError, match="simulated disk failure"):
        if operation == "upsert":
            store.upsert([{"id": "new", "text": "new memory"}])
        elif operation == "delete":
            store.delete(["old"])
        else:
            store.supersede("old", {"id": "new", "text": "new memory"})

    assert Path(store.cards_path).read_bytes() == previous
    assert json.dumps(store._cards, sort_keys=True) == previous_cards
    assert store._cards_gen == previous_generation
    assert store.health()["saveError"] == "simulated disk failure"
    assert not list(Path(store.data_dir).glob("*.tmp"))

    monkeypatch.setattr(store_mod.os, "replace", original_replace)
    assert store.upsert([{"id": "retry", "text": "retried memory"}]) == 1
    assert store.health()["saveError"] is None


def test_invalid_replacement_does_not_supersede_old_card(store):
    assert store.supersede("old", {}) == 0
    assert store._cards["old"]["status"] == "active"


@pytest.mark.parametrize("endpoint,payload", [
    ("/upsert", {"cards": [{"id": "new", "text": "new memory"}]}),
    ("/delete", {"ids": ["old"]}),
    ("/supersede", {"oldId": "old", "card": {"id": "new", "text": "new memory"}}),
])
def test_failed_write_is_reported_by_http_api(store, monkeypatch, endpoint, payload):
    server = MemorySidecarServer(store, port=0, warmup=False)
    port = server.start()

    def fail_replace(*args):
        raise OSError("simulated disk failure")

    monkeypatch.setattr(store_mod.os, "replace", fail_replace)
    try:
        with httpx.Client(trust_env=False, timeout=5) as client:
            response = client.post("http://127.0.0.1:%d%s" % (port, endpoint), json=payload)
        assert response.status_code == 500
        assert response.json()["ok"] is False
        assert "simulated disk failure" in response.json()["error"]
        assert set(store._cards) == {"old"}
    finally:
        server.stop()
