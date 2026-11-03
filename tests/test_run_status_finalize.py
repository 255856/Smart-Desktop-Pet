"""run 状态收尾：每条出口都必须留下终态，绝不许永远「进行中」。

覆盖：
  ① 正常回复            → success
  ② 收尾过程抛异常      → failed
  ③ 主人中断            → cancelled（不是 running）
  ④ 整轮预算超时        → failed（失败收尾自己炸了也要 failed）
  ⑤ 语音任务 done/failed → 对应状态，**且只收等它的那一轮**（不许收错下一轮）
  ⑥ 上一个进程遗留的 running 行 → 启动回收变 failed，正在跑的那条不受影响

这一组测试全部用 tmp 库（主人的 data/traces.db 是活的，绝不碰）。
用到 ChatWindow 的地方一律「借方法不建窗口」：只把要测的那几个收尾函数
绑到一个轻量 stub 上，避免起 Qt 窗口拖慢/污染。
"""
import sqlite3
import subprocess
import sys
import time
import types

import pytest

from app.brain.trace import ORPHAN_REASON, TraceRecorder, run_is_live
from app.ui.chat_window import ChatWindow


# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------

def _recorder(tmp_path) -> TraceRecorder:
    return TraceRecorder(tmp_path / "traces.db")


def _row(rec: TraceRecorder, rid: str) -> dict:
    run = rec.get_run(rid)
    assert run is not None, "run 行不见了：%s" % rid
    return run


def _exec(db_path, sql, args=()):
    """直接写一行（模拟上一个进程 / 老版本留下的数据）。"""
    c = sqlite3.connect(str(db_path))
    try:
        c.execute(sql, args)
        c.commit()
    finally:
        c.close()


def _dead_pid() -> int:
    """一个**确实已经退出**的进程 pid（真的起一个再等它退）。"""
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait(timeout=30)
    return int(p.pid)


class _RunHost:
    """只借用 ChatWindow 的 run 收尾逻辑的对象（不建 Qt 窗口）。"""

    _finalize_trace_turn = ChatWindow._finalize_trace_turn
    _end_trace_run = ChatWindow._end_trace_run
    _finish_voice_run = ChatWindow._finish_voice_run
    _trace_pending_voice = ChatWindow._trace_pending_voice
    _settle_leftover_voice_runs = ChatWindow._settle_leftover_voice_runs

    def __init__(self, rec: TraceRecorder, rid=None):
        self.trace = rec
        self._trace_run_id = rid
        self._run_voice_jobs = set()
        self._voice_pending_jobs = {}
        self._deferred_run_jobs = {}
        self._user_stopped = False
        self._generating = False
        self._current_bot_msg = None


def _parsed(text="唱好啦", emotion=None):
    return types.SimpleNamespace(
        text=text,
        emotion=types.SimpleNamespace(value=emotion) if emotion else None)


# ---------------------------------------------------------------------------
# ① 正常回复 → success
# ---------------------------------------------------------------------------

def test_normal_reply_finishes_run_as_success(tmp_path):
    rec = _recorder(tmp_path)
    try:
        rid = rec.begin_run("普通对话")
        host = _RunHost(rec, rid)
        host._finalize_trace_turn(_parsed("在呢，主人~"))
        run = _row(rec, rid)
        assert run["status"] == "success", run["status"]
        assert run["finished_at"], "success 但没写 finished_at"
        assert run["final_answer"] == "在呢，主人~"
        assert host._trace_run_id is None, "收尾之后还挂着 rid（下一轮会被覆盖）"
    finally:
        rec.close()


# ---------------------------------------------------------------------------
# ② 收尾过程抛异常 → failed
# ---------------------------------------------------------------------------

def test_exception_while_finalizing_still_ends_run(tmp_path):
    rec = _recorder(tmp_path)
    try:
        rid = rec.begin_run("会炸的一轮")

        class _Host(_RunHost):
            _finalize_reply = ChatWindow._finalize_reply

            def __init__(self):
                super().__init__(rec, rid)
                self._finalize_parsed = _parsed("半截回答")
                self._finalize_pending = True
                self._finalize_watchdog = types.SimpleNamespace(stop=lambda: None)
                self._current_bot_msg = types.SimpleNamespace(tools=[])
                self._reply_pacing_on = False
                self._reply_stopped = False
                self._reply_queue = []
                self._reply_final = True

            def _do_finalize_reply(self, parsed):
                raise RuntimeError("写库炸了")

        _Host()._finalize_reply()
        run = _row(rec, rid)
        assert run["status"] == "failed", run["status"]
        assert "收尾的时候出错了" in (run["final_answer"] or "")
    finally:
        rec.close()


# ---------------------------------------------------------------------------
# ③ 主人中断 → cancelled
# ---------------------------------------------------------------------------

def test_user_stop_finishes_run_as_cancelled(tmp_path):
    rec = _recorder(tmp_path)
    try:
        rid = rec.begin_run("被主人叫停")
        host = _RunHost(rec, rid)
        host._user_stopped = True          # _on_stop 会打上这个标记
        host._finalize_trace_turn(_parsed("说到一半"))
        run = _row(rec, rid)
        assert run["status"] == "cancelled", run["status"]
        assert run["status"] != "running"
        assert run["finished_at"]
    finally:
        rec.close()


# ---------------------------------------------------------------------------
# ④ 整轮预算超时 → failed（失败收尾自己再炸也照样 failed）
# ---------------------------------------------------------------------------

def test_turn_budget_timeout_finishes_run_as_failed(tmp_path):
    rec = _recorder(tmp_path)
    try:
        rid = rec.begin_run("超时的一轮")

        class _Host(_RunHost):
            _on_turn_budget_exceeded = ChatWindow._on_turn_budget_exceeded
            _finish_turn_failed = ChatWindow._finish_turn_failed

            backend = "lightweight"
            _turn_first_token_s = 60
            _turn_budget_s = 120

            def __init__(self):
                super().__init__(rec, rid)
                self._generating = True
                self._turn_started_at = time.time() - 5
                self._turn_first_progress_at = 0.0
                self._turn_aborted = False

            def _detach_worker(self):
                pass

            def _failed_body(self, err, prefix):
                # 收尾自己再炸一次 —— finally 仍必须把 run 收成 failed
                raise RuntimeError("渲染失败")

            def _release_turn_state(self):
                self._generating = False

        _Host()._on_turn_budget_exceeded()
        run = _row(rec, rid)
        assert run["status"] == "failed", run["status"]
        assert run["finished_at"]
    finally:
        rec.close()


# ---------------------------------------------------------------------------
# ⑤ 语音任务 done / failed → 对应状态；且只收「等它的那一轮」
# ---------------------------------------------------------------------------

def _voice_round(rec: TraceRecorder) -> (_RunHost, str):
    """一轮「我去唱」：有最终回答，但后台合成还没回来 → 先记 running。"""
    rid = rec.begin_run("唱首起风了")
    host = _RunHost(rec, rid)
    host._voice_pending_jobs = {"job-1": {"job_id": "job-1"}}
    host._run_voice_jobs = {"job-1"}          # 这一轮自己发起的合成
    host._finalize_trace_turn(_parsed("我这就去唱~"))
    assert _row(rec, rid)["status"] == "running"   # 收尾了但状态还挂着
    assert host._trace_run_id is None, "延迟收尾的 rid 不许留在 _trace_run_id 上"
    assert rid in host._deferred_run_jobs
    return host, rid


def test_voice_job_done_finishes_deferred_run(tmp_path):
    rec = _recorder(tmp_path)
    try:
        host, rid = _voice_round(rec)
        host._voice_pending_jobs.pop("job-1")      # 合成到货
        host._finish_voice_run("success", "唱好了")
        run = _row(rec, rid)
        assert run["status"] == "success", run["status"]
        assert host._deferred_run_jobs == {}
    finally:
        rec.close()


def test_voice_job_failed_finishes_deferred_run(tmp_path):
    rec = _recorder(tmp_path)
    try:
        host, rid = _voice_round(rec)
        host._voice_pending_jobs.pop("job-1")
        host._finish_voice_run("failed", "合成失败：跑飞了")
        assert _row(rec, rid)["status"] == "failed"
    finally:
        rec.close()


def test_late_voice_result_does_not_kill_the_next_turn(tmp_path):
    """迟到 10 分钟的合成结果只许收它自己那一轮，不许把下一轮按掉。

    这正是主人实测的现场：先叫唱歌（那条永远进行中），再普通聊天，
    结果两条都不对 —— 一条收不掉，一条被提前收掉。
    """
    rec = _recorder(tmp_path)
    try:
        host, sing_rid = _voice_round(rec)
        # 主人接着又聊了一句（下一轮开始）
        next_rid = rec.begin_run("在吗")
        host._trace_run_id = next_rid
        host._run_voice_jobs = set()          # 新一轮清空本轮语音登记
        host._voice_pending_jobs.pop("job-1")  # 上一轮的合成现在才回来
        host._finish_voice_run("success", "唱好了")

        assert _row(rec, sing_rid)["status"] == "success", "唱歌那一轮没收尾"
        assert _row(rec, next_rid)["status"] == "running", "下一轮被迟到结果提前收掉了"
        assert host._trace_run_id == next_rid, "正在跑的那一轮 rid 被改写了"
    finally:
        rec.close()


def test_leftover_voice_run_is_not_left_running(tmp_path):
    """监控表空了却没收到结果 → 判 failed，绝不永远「进行中」。"""
    rec = _recorder(tmp_path)
    try:
        host, rid = _voice_round(rec)
        host._voice_pending_jobs.pop("job-1")
        host._settle_leftover_voice_runs()
        assert _row(rec, rid)["status"] == "failed"
    finally:
        rec.close()


# ---------------------------------------------------------------------------
# ⑥ 孤儿回收：上一个进程留下的 running 行
# ---------------------------------------------------------------------------

def test_orphan_run_from_dead_process_is_reclaimed(tmp_path):
    rec = _recorder(tmp_path)
    try:
        # 上一个进程留下的 running（进程已经没了）
        _exec(rec.db_path,
              "INSERT INTO runs (id, goal, mode, started_at, status, meta_json) "
              "VALUES ('rdead', '上次没跑完', 'react', ?, 'running', '{}')",
              (time.time() - 600,))
        c = sqlite3.connect(str(rec.db_path))
        c.execute("UPDATE runs SET pid=? WHERE id='rdead'", (_dead_pid(),))
        c.commit()
        c.close()

        # 老版本没有 pid 的行（比本进程起得早）
        _exec(rec.db_path,
              "INSERT INTO runs (id, goal, mode, started_at, status, meta_json) "
              "VALUES ('rold', '老版本留下的', 'react', ?, 'running', '{}')",
              (time.time() - 7200,))

        n = rec.reclaim_orphan_runs()
        assert n >= 2, "两条孤儿都该被判死，实际 %s" % n

        dead = _row(rec, "rdead")
        assert dead["status"] == "failed", dead["status"]
        assert dead["finished_at"], "判死要写 finished_at"
        assert dead["final_answer"] == ORPHAN_REASON, dead["final_answer"]
        assert dead["meta"]["finalize_reason"] == ORPHAN_REASON

        old = _row(rec, "rold")
        assert old["status"] == "failed", old["status"]
    finally:
        rec.close()


def test_reclaim_leaves_live_and_current_runs_alone(tmp_path):
    rec = _recorder(tmp_path)
    try:
        # 本进程正在跑的那一条
        mine = rec.begin_run("正在跑的这一轮")
        # 同一进程里另一条「没收尾」的（例如另一个 recorder 实例的活 run）
        alive_other = subprocess.Popen([sys.executable, "-c", "import time;time.sleep(30)"])
        _exec(rec.db_path,
              "INSERT INTO runs (id, goal, mode, started_at, status, pid) "
              "VALUES ('rlive', '本进程还在跑', 'react', ?, 'running', ?)",
              (time.time() - 5, alive_other.pid))
        try:
            rec.reclaim_orphan_runs()
            assert _row(rec, mine)["status"] == "running", "把自己正在跑的判死了"
            assert _row(rec, "rlive")["status"] == "running", "把活的进程判死了"
        finally:
            alive_other.kill()
            alive_other.wait(timeout=30)
        # 进程没了之后再收一次 → 这条才算孤儿
        assert rec.reclaim_orphan_runs() >= 1
        assert _row(rec, "rlive")["status"] == "failed"
        assert _row(rec, mine)["status"] == "running"
    finally:
        rec.close()


def test_run_without_pid_but_newer_than_this_process_is_kept(tmp_path):
    """没有 pid 但比本进程起得晚 → 只能是别的活进程写的，不许判死。"""
    rec = _recorder(tmp_path)
    try:
        _exec(rec.db_path,
              "INSERT INTO runs (id, goal, mode, started_at, status) "
              "VALUES ('rfresh', '别的活进程刚写的', 'react', ?, 'running')",
              (time.time() + 1,))
        assert rec.reclaim_orphan_runs() == 0
        assert _row(rec, "rfresh")["status"] == "running"
    finally:
        rec.close()


# ---------------------------------------------------------------------------
# 控制台：alive 判定（Dashboard 靠它决定要不要说「进行中」）
# ---------------------------------------------------------------------------

def test_list_runs_marks_dead_running_as_not_alive(tmp_path):
    rec = _recorder(tmp_path)
    try:
        _exec(rec.db_path,
              "INSERT INTO runs (id, goal, mode, started_at, status, pid) "
              "VALUES ('rdead2', '死掉的', 'react', ?, 'running', ?)",
              (time.time() - 60, _dead_pid()))
        rid = rec.begin_run("活着的")
        runs = {r["id"]: r for r in rec.list_runs(limit=10)}
        assert runs["rdead2"]["alive"] is False, "死了的 run 还被当成活着"
        assert runs[rid]["alive"] is True
        assert run_is_live(runs["rdead2"]) is False
        # 已结束的 run 跟存活无关
        rec.end_run(rid, "done", "success")
        assert run_is_live(_row(rec, rid)) is True
    finally:
        rec.close()
