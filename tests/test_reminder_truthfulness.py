"""提醒工具「不许撒谎」回归测试。

实测 bug：add_reminder 的回复写着「已加系统级兜底：即使我关掉，到点 Windows
也会响」，但 schtasks 里根本查不到 desktop-pet-alarm-* 任务。查下来两处原因：

  1. win_alarm 挂了 @atexit.register 的 cleanup_stale()：**任何** import 了它的
     进程一退出，就把所有 desktop-pet-alarm-* 任务删掉——包括还没到点的兜底。
     工具刚说完「关掉也会响」，进程一退任务就被自己删了。
  2. 工具层在「非 Windows / schtasks 失败 / 抛异常」时返回空串，模型看不到任何
     提示，容易替工具把话说满；arm() 也只看 schtasks 的返回码，不做核实。

本文件锁住：只有**真的注册成功**才允许说「已加系统级兜底」，其余情况一律
如实说「没能加系统级兜底，只在本进程内提醒」。
"""
from __future__ import annotations

import importlib
import time
from types import SimpleNamespace

import pytest

from app.core import win_alarm
from app.engine.tools import _reminder


class _FakeStore:
    """不碰 Qt、不碰磁盘的最小 ReminderStore 替身。"""

    def __init__(self) -> None:
        self.items: dict[str, SimpleNamespace] = {}
        self.last_save_ok = True
        self._seq = 0

    def add(self, delay_seconds, text):
        self._seq += 1
        item = SimpleNamespace(id=f"r{self._seq}", text=text,
                               fire_at=time.time() + delay_seconds, done=False)
        self.items[item.id] = item
        return item

    def list(self):
        return list(self.items.values())

    def remove(self, rid):
        return self.items.pop(rid, None) is not None


@pytest.fixture
def add_reminder():
    """返回 (调用器, 伪造的 store)，每个用例一套干净的。"""
    store = _FakeStore()
    from app.engine.tools._core import ToolRegistry
    reg = ToolRegistry()
    _reminder.register(reg, reminders=store)
    fn = reg.get("add_reminder").fn
    return fn, store


# ---------------------------------------------------------------------------
# 1) 只有真注册成功才许说「已加系统级兜底」
# ---------------------------------------------------------------------------

def test_arm_success_names_the_real_task(add_reminder, monkeypatch):
    fn, store = add_reminder
    monkeypatch.setattr(win_alarm, "is_available", lambda: True)
    monkeypatch.setattr(win_alarm, "arm",
                        lambda *a, **k: "desktop-pet-alarm-abc123")
    out = fn(text="喝水", delay_minutes=30)
    assert "已设置提醒" in out
    assert "已加系统级兜底（Windows 计划任务 desktop-pet-alarm-abc123）" in out, out
    assert "只在本进程内提醒" not in out
    assert len(store.list()) == 1


def test_not_windows_admits_process_only(add_reminder, monkeypatch):
    fn, _ = add_reminder
    monkeypatch.setattr(win_alarm, "is_available", lambda: False)
    out = fn(text="喝水", delay_minutes=30)
    assert "已设置提醒" in out
    assert "已加系统级兜底" not in out, out
    assert "没能加系统级兜底" in out
    assert "只在本进程内提醒" in out


def test_schtasks_failure_admits_process_only(add_reminder, monkeypatch):
    fn, _ = add_reminder
    monkeypatch.setattr(win_alarm, "is_available", lambda: True)
    monkeypatch.setattr(win_alarm, "arm", lambda *a, **k: "")
    out = fn(text="喝水", delay_minutes=30)
    assert "已加系统级兜底" not in out, out
    assert "没能加系统级兜底（schtasks 注册失败）" in out
    assert "只在本进程内提醒" in out


def test_arm_exception_admits_process_only(add_reminder, monkeypatch):
    fn, _ = add_reminder

    def boom(*a, **k):
        raise RuntimeError("schtasks 炸了")

    monkeypatch.setattr(win_alarm, "is_available", lambda: True)
    monkeypatch.setattr(win_alarm, "arm", boom)
    out = fn(text="喝水", delay_minutes=30)
    assert "已加系统级兜底" not in out, out
    assert "注册时出错" in out
    assert "只在本进程内提醒" in out


def test_too_close_admits_process_only(add_reminder, monkeypatch):
    fn, _ = add_reminder
    monkeypatch.setattr(win_alarm, "is_available", lambda: True)
    monkeypatch.setattr(win_alarm, "arm", lambda *a, **k: "")
    out = fn(text="马上喝水", delay_minutes=0.5)     # 30 秒，够不到 2 分钟
    assert "已加系统级兜底" not in out, out
    assert "离现在太近" in out
    assert "只在本进程内提醒" in out


def test_at_time_path_is_also_honest(add_reminder, monkeypatch):
    """at_time 分支和 delay_minutes 分支的文案必须一样诚实。"""
    fn, _ = add_reminder
    monkeypatch.setattr(win_alarm, "is_available", lambda: False)
    out = fn(text="喝水", at_time="23:59")
    assert "已设置提醒" in out
    assert "已加系统级兜底" not in out, out
    assert "只在本进程内提醒" in out


# ---------------------------------------------------------------------------
# 2) win_alarm.arm() 必须核实任务真的存在，不许报假成功
# ---------------------------------------------------------------------------

def test_arm_returns_empty_when_task_cannot_be_verified(monkeypatch):
    """schtasks /create 返回 0，但 /query 查不到 → 按未注册处理。"""
    monkeypatch.setattr(win_alarm, "_IS_WINDOWS", True)
    calls = []

    def fake_run(args, timeout=15.0):
        calls.append(args)
        if "/query" in args:
            return 1, "ERROR: 找不到任务"
        return 0, "SUCCESS"

    monkeypatch.setattr(win_alarm, "_run", fake_run)
    assert win_alarm.arm(time.time() + 600, "x", key="k-verify") == ""
    assert any("/create" in c for c in calls), "应该真的尝试注册过"
    assert any("/query" in c for c in calls), "建完必须核实一次"


def test_arm_returns_name_when_task_verified(monkeypatch):
    monkeypatch.setattr(win_alarm, "_IS_WINDOWS", True)

    def fake_run(args, timeout=15.0):
        return 0, "SUCCESS"

    monkeypatch.setattr(win_alarm, "_run", fake_run)
    name = win_alarm.arm(time.time() + 600, "x", key="k-ok")
    assert name == win_alarm.task_name_for("k-ok")


def test_task_exists_is_read_only_query(monkeypatch):
    monkeypatch.setattr(win_alarm, "_IS_WINDOWS", True)
    seen = []

    def fake_run(args, timeout=15.0):
        seen.append(args)
        return (0, "ok") if "/query" in args else (1, "unexpected")

    monkeypatch.setattr(win_alarm, "_run", fake_run)
    assert win_alarm.task_exists("desktop-pet-alarm-x") is True
    assert all("/query" in a for a in seen), "核实只许查询，不许建/删"
    assert not any("/create" in a or "/delete" in a for a in seen)


# ---------------------------------------------------------------------------
# 3) 退出时不许删掉还没到点的兜底任务（「关掉也会响」的前提）
# ---------------------------------------------------------------------------

def test_no_exit_hook_that_wipes_live_alarms():
    """退出钩子会把「关掉也会响」变成假话，必须彻底没有。"""
    assert not hasattr(win_alarm, "_cleanup_on_exit"), (
        "win_alarm 不能再注册 atexit 清场：那会删掉还没到点的兜底任务")


def test_reimport_registers_no_atexit_callback():
    import atexit as _atexit
    n_before = getattr(_atexit, "_ncallbacks", None)
    if n_before is None:                      # pragma: no cover - 非 CPython
        pytest.skip("当前解释器没有 atexit._ncallbacks")
    before = n_before()
    importlib.reload(win_alarm)
    assert n_before() == before, "重新 import win_alarm 不应注册退出回调"
