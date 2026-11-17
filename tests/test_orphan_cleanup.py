"""清理进程前必须验证归属和属主存活状态，不执行真实终止操作。"""
import json
from types import SimpleNamespace

import pytest

from app.core.platform import orphan_cleanup as cleanup


@pytest.fixture
def processes(monkeypatch):
    import psutil
    items = {}

    def get(pid):
        if pid not in items:
            raise psutil.NoSuchProcess(pid)
        return items[pid]

    monkeypatch.setattr(psutil, "Process", get)
    return items


def _child(marker, created=200.0):
    return SimpleNamespace(
        environ=lambda: {cleanup._OWNER_ENV: json.dumps(marker)},
        create_time=lambda: created,
        is_running=lambda: True,
    )


def _marker(**changes):
    return {"root": str(cleanup._ROOT), "pid": 101, "created": 100.0, **changes}


def test_active_owner_is_protected(processes):
    processes[202] = _child(_marker())
    processes[101] = SimpleNamespace(is_running=lambda: True, create_time=lambda: 100.0)
    assert cleanup._owned_orphan(202) is None


def test_missing_owner_allows_owned_child(processes):
    processes[202] = _child(_marker())
    assert cleanup._owned_orphan(202) is processes[202]


def test_reused_owner_pid_is_not_treated_as_original_owner(processes):
    processes[202] = _child(_marker())
    processes[101] = SimpleNamespace(is_running=lambda: True, create_time=lambda: 300.0)
    assert cleanup._owned_orphan(202) is processes[202]


@pytest.mark.parametrize("marker", [
    {}, _marker(root="C:/another-project"), _marker(pid=0),
    _marker(created="bad"), _marker(created=float("nan")), _marker(created=250.0),
])
def test_unknown_or_invalid_ownership_is_protected(processes, marker):
    processes[202] = _child(marker)
    assert cleanup._owned_orphan(202) is None


def test_find_does_not_rely_on_script_name_alone(monkeypatch):
    monkeypatch.setattr(cleanup, "_iter_python_processes", lambda: iter([
        (202, "python -m infer.cli"), (203, "python scripts/rvc/rvc_sing.py"),
    ]))
    monkeypatch.setattr(cleanup, "_owned_orphan", lambda pid: None)
    assert cleanup.find_orphans() == []


def test_sweep_rechecks_ownership_before_terminating(monkeypatch):
    monkeypatch.setattr(cleanup, "find_orphans", lambda: [(202, "python -m infer.cli")])
    monkeypatch.setattr(cleanup, "_owned_orphan", lambda pid: None)
    assert cleanup.sweep_orphan_processes() == []


def test_sweep_terminates_only_verified_processes(monkeypatch):
    killed = []
    child = SimpleNamespace(pid=203)
    process = SimpleNamespace(children=lambda **kwargs: [child], kill=lambda: killed.append(202))
    monkeypatch.setattr(cleanup, "find_orphans", lambda: [(202, "python -m infer.cli")])
    monkeypatch.setattr(cleanup, "_owned_orphan", lambda pid: process if pid == 202 else None)
    assert cleanup.sweep_orphan_processes() == [202]
    assert killed == [202]


def test_environment_preserves_caller_and_replaces_stale_owner(processes, monkeypatch):
    monkeypatch.setattr(cleanup.os, "getpid", lambda: 101)
    processes[101] = SimpleNamespace(create_time=lambda: 100.0)
    original = {"KEEP": "value", cleanup._OWNER_ENV: "stale"}
    result = cleanup.owned_process_env(original)
    assert original[cleanup._OWNER_ENV] == "stale"
    assert result["KEEP"] == "value"
    assert json.loads(result[cleanup._OWNER_ENV]) == _marker()
