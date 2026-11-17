import threading
from types import SimpleNamespace

from app.agents.runtime.proactive import ProactiveBrain
from app.core.configuration.config import LLMConfig
from app.modules.pet.state import PetState


def test_rescheduling_does_not_leave_timers_running_after_stop(qapp):
    from app.core.qt.qt_compat import QTimer
    brain = ProactiveBrain(
        llm_cfg=LLMConfig(api_key="test-key"), persona="test",
        state=PetState(), memory=None, char_name="test",
    )
    brain._schedule()
    brain.apply_interval(2, 6)
    brain._schedule()
    assert sum(timer.isActive() for timer in brain.findChildren(QTimer)) == 1
    brain.stop()
    assert not any(timer.isActive() for timer in brain.findChildren(QTimer))


def test_proactive_memory_reads_run_in_worker_and_do_not_overlap(qapp, monkeypatch):
    gui_thread = threading.get_ident()
    started = threading.Event()
    release = threading.Event()
    read_threads = []
    contexts = []

    class Memory:
        def recent(self, count):
            read_threads.append(threading.get_ident())
            started.set()
            if not release.wait(5):
                raise TimeoutError("memory read was not released")
            return [SimpleNamespace(content="recent memory")]

        def recent_shared(self, count):
            read_threads.append(threading.get_ident())
            return [SimpleNamespace(content="shared memory")]

    brain = ProactiveBrain(
        llm_cfg=LLMConfig(api_key="test-key"), persona="test",
        state=PetState(), memory=Memory(), char_name="test",
    )
    monkeypatch.setattr(brain, "_schedule", lambda: None)
    monkeypatch.setattr(brain, "is_sleeping", lambda: False)
    monkeypatch.setattr(brain, "_read_idle_minutes", lambda: None)
    monkeypatch.setattr(brain, "_is_in_meeting", lambda: False)
    monkeypatch.setattr(brain, "_build_aw_context", lambda: "")
    monkeypatch.setattr(brain, "_fetch_focus_line", lambda: "")
    monkeypatch.setattr(brain, "_recent_dialogue", lambda count: [])
    monkeypatch.setattr(brain, "_pick_ideas", lambda count: [])
    monkeypatch.setattr(brain, "_routine_hint_for_now", lambda: "")
    monkeypatch.setattr(brain, "_compose",
                        lambda context: contexts.append(context) or (None, None))

    try:
        brain._fire()
        assert started.wait(2)
        worker = brain._worker
        brain._fire()
        assert brain._worker is worker
        assert read_threads[0] != gui_thread
    finally:
        release.set()
        if brain._worker is not None:
            assert brain._worker.wait(5000)

    assert len(read_threads) == 2
    assert all(thread_id != gui_thread for thread_id in read_threads)
    assert contexts[0]["memories"] == ["recent memory"]
    assert contexts[0]["shared_memories"] == ["shared memory"]
