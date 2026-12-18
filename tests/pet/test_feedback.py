"""主线程原子反馈、持久去重、冷却和配额。"""
from dataclasses import replace
from types import SimpleNamespace
import threading
import time

import pytest

from app.core.configuration.companion_config import CompanionConfig
from app.core.configuration.config import Config
from app.modules.pet.feedback import FeedbackEvent, calculate_feedback
from app.modules.pet.state import PetState
from app.modules.pet.state_manager import StateManager


@pytest.fixture
def manager(qapp, tmp_path):
    mgr = StateManager(tmp_path, Config(), SimpleNamespace(reset_state=True))
    mgr.save_store.path = tmp_path / "state.json"
    mgr.save_store.write_on_update = False
    yield mgr
    mgr.reminders._timer.stop()


def event(kind="task_success", key="task", now=None, rid="root"):
    return FeedbackEvent(rid + ":feedback", rid, kind, key, time.time() if now is None else now)


def test_feedback_notifies_once_and_replay_survives_restart(manager):
    mgr = manager
    before = mgr.capture_snapshot()
    changes = []
    mgr.state_changed.connect(changes.append)
    ev = event()
    mgr.apply_feedback(ev)
    after = mgr.capture_snapshot()
    assert (after.mood, after.favor, after.exp) == (before.mood + 8, before.favor + 1, 20)
    assert after.version == before.version + 1
    assert len(changes) == 1
    assert mgr.apply_feedback(ev).reason == "duplicate"
    mgr.state = mgr.save_store.load()
    assert mgr.apply_feedback(ev).reason == "duplicate"
    assert mgr.state.exp == 20


def test_chat_and_task_quotas_cooldown_and_day_rollover(manager):
    mgr = manager
    import datetime
    now = datetime.datetime(2026, 11, 18, 12).timestamp()
    for i in range(12):
        mgr.apply_feedback(event("chat", now=now+i*61, rid=f"chat{i}"), now=now+i*61)
    assert mgr.state.exp == 0
    assert mgr.state.feeling == 73
    assert mgr.state.likability == pytest.approx(51)
    assert mgr.apply_feedback(event("chat", rid="too-fast", now=now+672), now=now+672).reason == "chat_cooldown"
    for i in range(12):
        mgr.apply_feedback(event(key=f"task{i}", rid=f"task{i}", now=now+900), now=now+900)
    assert mgr.state.exp == 200
    assert mgr.apply_feedback(event(key="task0", rid="repeat", now=now+901), now=now+901).reason == "task_cooldown"
    mgr.apply_feedback(event(key="new", rid="tomorrow", now=now+86400), now=now+86400)
    assert mgr.state.exp == 220


def test_neutral_rejection_and_failure_weights(manager):
    mgr = manager
    start = mgr.capture_snapshot()
    mgr.apply_feedback(event("neutral"))
    assert mgr.capture_snapshot().version == start.version
    mgr.apply_feedback(event("task_failure", rid="failure"))
    assert mgr.state.feeling == start.mood - 3
    assert mgr.state.likability == start.favor - .5
    assert mgr.state.exp == 0


def test_worker_enqueues_and_main_thread_applies_and_drains(manager, qapp):
    mgr = manager
    threads = []
    mgr.feedback_applied.connect(lambda *args: threads.append(threading.get_ident()))
    worker = threading.Thread(target=lambda: mgr.enqueue_feedback(event()))
    worker.start()
    worker.join()
    assert mgr.state.exp == 0
    qapp.processEvents()
    assert mgr.state.exp == 20
    assert threads == [threading.get_ident()]
    mgr.enqueue_feedback(event(key="quit", rid="quit"))
    mgr.on_about_to_quit()
    assert mgr.state.exp == 40


def test_save_failure_retains_receipt_without_reapplying(manager, monkeypatch):
    mgr = manager
    original = mgr.save_store.write_sync
    monkeypatch.setattr(mgr.save_store, "write_sync", lambda *_: (_ for _ in ()).throw(OSError("disk full")))
    ev = event()
    mgr.apply_feedback(ev)
    assert mgr.state.exp == 20 and mgr.save_store._dirty
    assert mgr.apply_feedback(ev).reason == "duplicate"
    monkeypatch.setattr(mgr.save_store, "write_sync", original)
    mgr.save_store._on_tick()
    assert mgr.save_store.load().exp == 20


def test_config_defaults_and_clamping_and_levelup(manager):
    mgr = manager
    assert (mgr.state.feeling, mgr.state.strength_food, mgr.state.likability) == (70, 80, 50)
    mgr.state.exp = 80
    mgr.state.feeling = 98
    mgr.state.likability = 99.8
    mgr.apply_feedback(event())
    assert (mgr.state.level, mgr.state.feeling, mgr.state.likability) == (2, 100, 100)
    restored = PetState.from_dict(mgr.state.to_dict())
    assert restored.feedback_ledger == mgr.state.feedback_ledger
    assert restored.version == mgr.state.version


def test_pure_calculation_does_not_mutate_and_rejects_stale_receipt():
    state = PetState.from_config()
    cfg = CompanionConfig()
    now = time.time()
    before = state.to_dict()
    assert calculate_feedback(state, event(now=now), cfg, now=now).exp == 20
    assert state.to_dict() == before
    assert calculate_feedback(state, event(now=now-8*86400), cfg, now=now).reason == "expired"
    cfg = replace(cfg, event_hooks=replace(cfg.event_hooks, task_success=replace(cfg.event_hooks.task_success, exp=7)))
    assert calculate_feedback(state, event(now=now), cfg, now=now).exp == 7


def test_positive_and_negative_task_allowances_are_independent(manager):
    mgr = manager
    now = time.time()
    mgr.state.feeling = 50
    mgr.state.likability = 50
    for i in range(20):
        mgr.apply_feedback(event("task_failure", key=f"bad{i}", rid=f"bad{i}", now=now), now=now)
    assert (mgr.state.feeling, mgr.state.likability, mgr.state.exp) == (41, 48.5, 0)
    assert mgr.apply_feedback(event("task_failure", key="bad0", rid="again", now=now), now=now).reason == "failure_cooldown"
    for i in range(20):
        mgr.apply_feedback(event(key=f"good{i}", rid=f"good{i}", now=now), now=now)
    assert (mgr.state.feeling, mgr.state.likability, mgr.state.exp) == (57, 51.5, 200)
    saved = mgr.save_store.load()
    assert saved.feedback_ledger["daily"]["failure_mood"] == 9
    assert saved.feedback_ledger["daily"]["task_mood"] == 16


def test_free_care_has_cooldown_and_never_grants_task_experience(manager, monkeypatch):
    mgr = manager
    now = time.time()
    monkeypatch.setattr("app.modules.pet.state_manager.time.time", lambda: now)
    mgr.state.strength_food = 50
    for i in range(30):
        assert mgr.on_eat_requested() is (i == 0)
        assert not mgr.on_care_requested()
    assert (mgr.state.strength_food, mgr.state.feeling, mgr.state.exp) == (65, 75, 0)
    for i in range(10):
        t = now + (i + 1) * 61
        mgr.apply_feedback(event("care_interact", rid=f"care{i}", now=t), now=t)
    assert mgr.state.feeling == 80
    assert mgr.state.likability == 53
    assert mgr.state.exp == 0
