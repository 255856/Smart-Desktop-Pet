"""Agent Trace：把每一次 Agent 运行的完整决策过程落盘到 SQLite。"""
from __future__ import annotations

import copy
import json
import logging
import os
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

log = logging.getLogger(__name__)

#: 一条 run「收尾后还挂着 running」最多再认多久。
#: 正常延迟收尾（后台合成）是分钟级；超过这个数说明收尾那条路没了。
RUN_STALE_CAP_S = 3600.0
#: 孤儿回收时写进 meta.finalize_reason / final_answer 的原因文案。
ORPHAN_REASON = "上一轮进程已退出"


def _pid_alive(pid) -> bool:
    """这个 pid 的进程还活着吗（只用标准库）。

    Windows 上**绝对不能**用 os.kill(pid, 0) 探活：那会把 sig=0 变成
    TerminateProcess，直接把主人的桌宠杀了。所以走 OpenProcess +
    GetExitCodeProcess；拿不到句柄就是进程没了。
    """
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            handle = k32.OpenProcess(0x1000 | 0x00100000, False, pid)  # QUERY_LIMITED|SYNCHRONIZE
            if not handle:
                return False
            try:
                code = wintypes.DWORD()
                if not k32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return False
                return code.value == 259          # STILL_ACTIVE
            finally:
                k32.CloseHandle(handle)
        except Exception:  # noqa: BLE001 - 探不到就当它死了（保守方向是「不误杀」）
            return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except Exception:  # noqa: BLE001
        return False
    return True


def run_is_live(run: dict, now: Optional[float] = None) -> bool:
    """这条 run 现在还算「在跑」吗（Dashboard 靠它决定要不要说「进行中」）。

    · status 不是 running：本来就结束了 → True（跟存活无关）；
    · running 且收尾时间已经超过 RUN_STALE_CAP_S：延迟收尾那条路断了 → False；
    · running 且属主 pid 已经没了 / 老库根本没记 pid：孤儿 → False。
    """
    if str(run.get("status") or "") != "running":
        return True
    now = time.time() if now is None else now
    fin = run.get("finished_at")
    try:
        if fin and (now - float(fin)) > RUN_STALE_CAP_S:
            return False
    except (TypeError, ValueError):
        pass
    pid = run.get("pid")
    if not pid:
        # 旧记录缺少进程标识，按历史记录处理。
        return False
    return _pid_alive(pid)


@dataclass
class TraceEvent:
    kind: str
    payload: dict
    ts: float = field(default_factory=time.time)
    seq: int = 0


@dataclass
class RunRecord:
    id: str
    goal: str
    mode: str
    final_answer: str = ""
    started_at: float = field(default_factory=time.time)
    finished_at: Optional[float] = None
    total_steps: int = 0
    tool_calls: int = 0
    status: str = "running"
    meta: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "id": self.id, "goal": self.goal, "mode": self.mode,
            "final_answer": self.final_answer,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "total_steps": self.total_steps,
            "tool_calls": self.tool_calls,
            "status": self.status,
            "meta": self.meta,
        }


class TraceRecorder:
    """线程安全的 SQLite trace recorder。"""

    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        # RLock：_conn() 内部会加锁，而调用方常写成 `with self._lock, self._conn() as c:`
        # （同一线程重入 RLock 是允许的，普通 Lock 会死锁）
        self._lock = threading.RLock()
        # 长连接：以前每次操作都新建 sqlite3.connect()、用完 commit()+close()。
        # 流式输出时每个 token 一次 → 实测 6.5 ms/token（连接 + commit 的 fsync），
        # 纯白占 GUI 线程。现在复用一条连接，连接开销全省。
        self._conn_obj = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn_obj.row_factory = sqlite3.Row
        self._apply_pragmas()
        self._init_schema()
        # 当前 run 上下文（嵌套：trace() 上下文管理器）
        self._current_run: Optional[str] = None
        self._seq_counter: dict[str, int] = {}
        self._tool_calls: dict[str, int] = {}
        # 本 recorder 自己的启动时刻 + 还没收尾的 run：
        # 孤儿回收靠这两个东西分清「上一轮进程留下的」和「我正在跑的」
        self._started_at: float = time.time()
        self._open_runs: set[str] = set()
        self._stats_cache = None
        self._stats_cache_key = None

    def _apply_pragmas(self) -> None:
        """WAL + synchronous=NORMAL。

        默认 synchronous=FULL 每次 commit 都 fsync，实测单次 insert+commit
        5.97 ms；换成 WAL + NORMAL 后同一操作 0.02 ms（约 300 倍）。
        trace 是本地可观测性数据，丢最后一次 commit 的风险可接受。
        WAL 顺带解决 Dashboard 进程读同一库时的写锁阻塞。
        """
        try:
            self._conn_obj.execute("PRAGMA journal_mode=WAL")
            self._conn_obj.execute("PRAGMA synchronous=NORMAL")
        except sqlite3.Error as e:  # pragma: no cover - 文件系统不支持 WAL 时降级
            log.debug("trace: WAL pragma 失败，沿用默认模式: %s", e)

    @contextmanager
    def _conn(self):
        """复用同一条连接（自带锁）。

        原来是「每次操作一个独立连接，退出时关闭（避免文件句柄泄漏）」。
        改成复用后仍要 commit —— 否则长连接会一直持有读事务，
        把别的进程（Dashboard 也在读同一个库）挡在写锁外面。
        """
        with self._lock:
            c = self._conn_obj
            try:
                yield c
                c.commit()
            except Exception:
                c.rollback()
                raise

    def close(self) -> None:
        """关闭底层连接（进程退出 / 窗口关闭 / 测试清理时调用）。"""
        with self._lock:
            try:
                self._conn_obj.commit()
            except Exception:  # noqa: BLE001
                pass
            try:
                self._conn_obj.close()
            except Exception:  # noqa: BLE001
                pass

    def __del__(self):  # pragma: no cover - 兜底，防止句柄泄漏到进程退出
        try:
            self.close()
        except Exception:  # noqa: BLE001
            pass

    def _init_schema(self) -> None:
        with self._lock, self._conn() as c:
            c.executescript("""
                CREATE TABLE IF NOT EXISTS runs (
                    id TEXT PRIMARY KEY,
                    goal TEXT,
                    mode TEXT,
                    final_answer TEXT,
                    started_at REAL,
                    finished_at REAL,
                    total_steps INTEGER DEFAULT 0,
                    tool_calls INTEGER DEFAULT 0,
                    status TEXT,
                    meta_json TEXT
                );
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT,
                    seq INTEGER,
                    kind TEXT,
                    payload_json TEXT,
                    ts REAL,
                    FOREIGN KEY(run_id) REFERENCES runs(id)
                );
                -- 首页和会话列表只读取最新几条，避免随历史增长反复排序整张表。
                CREATE INDEX IF NOT EXISTS idx_runs_started_at ON runs(started_at);
                CREATE INDEX IF NOT EXISTS idx_events_run ON events(run_id, seq);
                -- stats() 要按 kind 过滤 tool 事件；没有索引就是全表扫描
                CREATE INDEX IF NOT EXISTS idx_events_kind ON events(kind);
            """)
            self._migrate_columns(c)

    @staticmethod
    def _migrate_columns(c) -> None:
        """老库补列：pid / heartbeat_at（runs 表里已经有主人的历史数据，只能 ALTER）。

        没有 pid 的老行不补默认值 —— 留 NULL，回收时按「上一个进程留下的」处理，
        这正是我们要的语义。
        """
        try:
            cols = {row[1] for row in c.execute("PRAGMA table_info(runs)").fetchall()}
        except sqlite3.Error as e:  # pragma: no cover - 表刚建好不会走到
            log.debug("trace: 读 runs 表结构失败: %s", e)
            return
        for name, ddl in (("pid", "ALTER TABLE runs ADD COLUMN pid INTEGER"),
                          ("heartbeat_at", "ALTER TABLE runs ADD COLUMN heartbeat_at REAL")):
            if name in cols:
                continue
            try:
                c.execute(ddl)
            except sqlite3.Error as e:  # pragma: no cover - 并发跑两次迁移时可能撞车
                log.debug("trace: 补列 %s 失败: %s", name, e)

    def begin_run(self, goal: str, mode: str = "react",
                  meta: Optional[dict] = None, *, run_id: str | None = None) -> str:
        rid = run_id or f"r{uuid.uuid4().hex[:12]}"
        rec = RunRecord(id=rid, goal=goal, mode=mode, meta=meta or {})
        with self._lock, self._conn() as c:
            c.execute(
                "INSERT INTO runs (id, goal, mode, started_at, status, meta_json, "
                "pid, heartbeat_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (rid, goal, mode, rec.started_at, "running",
                 json.dumps(rec.meta, ensure_ascii=False),
                 os.getpid(), rec.started_at),
            )
        self._current_run = rid
        self._seq_counter[rid] = 0
        # 记进「未收尾」集合：进程被杀之前它就是活的证据（回收时不会碰它）
        self._open_runs.add(rid)
        log.debug("trace begin_run: %s goal=%r", rid, goal[:60])
        return rid

    def restore_mobile_runs(self, jobs) -> int:
        """只补有正文的旧任务。旧版没有完成时间和工具详情，不推算数据。"""
        with self._conn() as c:
            cur = c.executemany(
                "INSERT OR IGNORE INTO runs (id,goal,mode,started_at,status,final_answer,meta_json) "
                """VALUES (?,?,'mobile',?,?,?,'{"restored":true}')""",
                ((run, question, created, status, answer) for run, question, created, status, answer in jobs
                 if run and len(run) == 32 and all(ch in "0123456789abcdef" for ch in run)
                 and question and status != "running"),
            )
            return cur.rowcount

    def end_run(self, rid: str, final_answer: str = "",
                status: str = "success") -> None:
        now = time.time()
        with self._lock, self._conn() as c:
            cur = c.execute(
                "UPDATE runs SET finished_at=?, final_answer=?, status=?, "
                "total_steps=?, tool_calls=?, heartbeat_at=? WHERE id=?",
                (now, final_answer, status,
                 self._seq_counter.get(rid, 0),
                 self._tool_calls.get(rid, 0),
                 now, rid),
            )
            changed = cur.rowcount
        self._open_runs.discard(rid)
        if rid == self._current_run:
            self._current_run = None
        # 收尾必须留痕：rid + 最终 status（这条日志是「为什么它还是 running」的第一手证据）
        log.debug("trace end_run: %s status=%s 落库行数=%s", rid, status, changed)
        if not changed:
            log.warning("trace end_run: %s 在 runs 表里没有对应行（status=%s 没落库）",
                        rid, status)

    def heartbeat(self, rid: str) -> None:
        """给一条还在跑的 run 续心跳（长任务 / 延迟收尾时证明「我还活着」）。"""
        if not rid:
            return
        try:
            with self._lock, self._conn() as c:
                c.execute(
                    "UPDATE runs SET heartbeat_at=? WHERE id=? AND status='running'",
                    (time.time(), rid))
        except sqlite3.Error as e:  # pragma: no cover - 心跳失败不该影响聊天
            log.debug("trace heartbeat 失败: %s (%s)", rid, e)

    def reclaim_orphan_runs(self, reason: str = ORPHAN_REASON) -> int:
        """把上一个进程留下的 running 行判死（被杀 / 崩溃 / 直接关电）。

        三条都过才动手，宁可放过也不误杀正在跑的那一条：
          不是本 recorder 还没收尾的 run（self._open_runs）；
          行上的 pid 不是活着的进程（活进程可能还在跑它）；
          没有 pid 的老行：只判它比本进程启动得更早 —— 本进程启动之后才写
             进来的 running 只能是别的活进程写的，不动。
        """
        now = time.time()
        reclaimed = 0
        with self._lock, self._conn() as c:
            rows = c.execute(
                "SELECT id, pid, started_at, meta_json FROM runs "
                "WHERE status='running'").fetchall()
            for row in rows:
                rid = row["id"]
                if rid in self._open_runs:
                    continue                       # 本进程正在跑的这一条
                pid = row["pid"]
                if pid:
                    if _pid_alive(pid):
                        continue                   # 属主进程还活着
                elif float(row["started_at"] or 0.0) >= self._started_at:
                    continue                       # 比我起得晚，肯定是别的活进程
                try:
                    meta = json.loads(row["meta_json"] or "{}")
                    if not isinstance(meta, dict):
                        meta = {}
                except Exception:  # noqa: BLE001 - 坏 meta 不能挡住回收
                    meta = {}
                meta["finalize_reason"] = reason
                meta["reclaimed_at"] = now
                c.execute(
                    "UPDATE runs SET status='failed', finished_at=?, "
                    "final_answer=CASE WHEN COALESCE(final_answer,'')='' "
                    "THEN ? ELSE final_answer END, meta_json=? "
                    "WHERE id=? AND status='running'",
                    (now, reason, json.dumps(meta, ensure_ascii=False), rid))
                reclaimed += 1
        if reclaimed:
            log.info("trace: 回收 %d 条上一轮进程留下的 running run（%s）",
                     reclaimed, reason)
        return reclaimed

    def record(self, rid: Optional[str], kind: str,
               payload: dict) -> None:
        if rid is None:
            return
        with self._lock:
            self._seq_counter[rid] = self._seq_counter.get(rid, 0) + 1
            seq = self._seq_counter[rid]
            if kind == "tool":
                self._tool_calls[rid] = self._tool_calls.get(rid, 0) + 1
        with self._lock, self._conn() as c:
            c.execute(
                "INSERT INTO events (run_id, seq, kind, payload_json, ts) "
                "VALUES (?, ?, ?, ?, ?)",
                (rid, seq, kind,
                 json.dumps(payload, ensure_ascii=False, default=str),
                 time.time()),
            )

    def list_run_summaries(self, limit: int = 50) -> list[dict]:
        """列表只读标题和状态，跳过回复全文以及执行参数的 JSON 解码。"""
        limit = max(1, min(int(limit), 100))
        with self._conn() as c:
            rows = c.execute(
                "SELECT id, goal, mode, started_at, finished_at, total_steps, tool_calls, status, pid "
                "FROM runs ORDER BY started_at DESC, rowid DESC LIMIT ?", (limit,)
            ).fetchall()
        now = time.time()
        summaries = []
        for row in rows:
            summary = dict(row)
            summary["alive"] = run_is_live(summary, now)
            del summary["pid"], summary["finished_at"]
            summaries.append(summary)
        return summaries

    def list_runs(self, limit: int = 50, *, include_events: bool = False) -> list[dict]:
        limit = max(1, min(int(limit), 100))
        with self._conn() as c:
            rows = c.execute(
                # rowid DESC 兜底：started_at 相同（同一次时钟 tick 内开的 run）
                # 时排序必须有确定顺序，否则「最新在前」会随机。
                "SELECT * FROM runs ORDER BY started_at DESC, rowid DESC LIMIT ?",
                (limit,)).fetchall()
            # 一次查完所有 run 的 events（原来每个 run 查一次 → 1+limit 次查询）
            ids = [r["id"] for r in rows]
            events_by_run: dict[str, list[dict]] = {}
            if ids and include_events:
                placeholders = ",".join("?" * len(ids))
                ev_rows = c.execute(
                    f"SELECT * FROM events WHERE run_id IN ({placeholders}) "
                    f"ORDER BY run_id, seq", ids,
                ).fetchall()
                for e in ev_rows:
                    events_by_run.setdefault(e["run_id"], []).append({
                        "seq": e["seq"], "kind": e["kind"],
                        "payload": json.loads(e["payload_json"] or "{}"),
                        "ts": e["ts"],
                    })
            out: list[dict] = []
            now = time.time()
            for r in rows:
                run = _row_to_run(r)
                # list_runs 也带 events，让 UI 一次渲染完整
                if include_events:
                    run["events"] = events_by_run.get(run["id"], [])
                # alive：这条 run 现在还算不算「在跑」——Dashboard 靠它
                # 决定该不该继续说「进行中」（孤儿一律不许）
                run["alive"] = run_is_live(run, now)
                out.append(run)
            return out

    def get_run(self, rid: str, *, event_limit: int = 200, event_offset: int = 0) -> Optional[dict]:
        event_limit = max(1, min(int(event_limit), 500))
        event_offset = max(0, int(event_offset))
        with self._conn() as c:
            row = c.execute("SELECT * FROM runs WHERE id=?",
                            (rid,)).fetchone()
            if not row:
                return None
            run = _row_to_run(row)
            run["alive"] = run_is_live(run)
            events = c.execute(
                "SELECT * FROM events WHERE run_id=? ORDER BY seq LIMIT ? OFFSET ?",
                (rid, event_limit + 1, event_offset)).fetchall()
            run["events_next_offset"] = event_offset + event_limit if len(events) > event_limit else None
            events = events[:event_limit]
            run["events"] = [
                {"seq": e["seq"], "kind": e["kind"],
                 "payload": json.loads(e["payload_json"] or "{}"),
                 "ts": e["ts"]}
                for e in events
            ]
            return run

    def stats(self) -> dict:
        """统计信息：run 数 / 成功率 / 平均步骤 / 平均耗时 / 工具调用分布。"""
        with self._conn() as c:
            # data_version 捕捉其它连接/进程提交；total_changes 捕捉本连接写入。
            key = (c.total_changes, c.execute("PRAGMA data_version").fetchone()[0])
            if self._stats_cache is not None and key == self._stats_cache_key:
                return copy.deepcopy(self._stats_cache)
            row = c.execute("""
                SELECT COUNT(*) AS total,
                       COUNT(CASE WHEN status IN ('success','chat') THEN 1 END) AS success,
                       COUNT(CASE WHEN status IN ('failed','failure','partial','provider_error') THEN 1 END) AS failed,
                       COUNT(CASE WHEN status='running' THEN 1 END) AS running,
                       COUNT(CASE WHEN status='cancelled' THEN 1 END) AS cancelled,
                       AVG(CASE WHEN status IN ('success','chat') THEN total_steps END) AS avg_steps,
                       AVG(finished_at - started_at) AS avg_duration,
                       MAX(started_at) AS last_active_at FROM runs
            """).fetchone()
            total, success, failed, running, cancelled = row[:5]
            avg_steps, avg_duration, last_active_at = row[5] or 0, row[6] or 0, row[7]
            tool_counter = self._tool_distribution(c)
            total_tool_calls = c.execute(
                "SELECT COUNT(*) FROM events WHERE kind='tool'").fetchone()[0]
            result = {
                "total_runs": total,
                "success_runs": success,
                "failed_runs": failed,
                "running_runs": running,
                "cancelled_runs": cancelled,
                # 取消、确认与策略限制没有明确成败，不进入成功率分母。
                "completed_runs": success + failed,
                "success_rate": round(success / (success + failed), 3) if success + failed else 0,
                "avg_steps": round(avg_steps, 2),
                "avg_duration": round(avg_duration, 2),
                "total_tool_calls": total_tool_calls,
                "last_active_at": last_active_at,
                "tool_distribution": dict(tool_counter),
            }
            self._stats_cache_key = key
            self._stats_cache = result
            return copy.deepcopy(result)

    def _tool_distribution(self, c) -> dict:
        """工具调用分布（tool 事件按工具名计数）。

        原来是把**所有**历史 tool 事件读出来逐条 json.loads——事件表一大
        就变成全表扫描 + 全量 JSON 解析（stats 每次请求都调一次）。
        现在优先让 SQLite 用 json_extract 直接分组；SQLite 没编译 JSON1
        时退回原来的 Python 逻辑（结果一致，只是慢一点）。
        """
        from collections import Counter
        try:
            rows = c.execute(
                "SELECT COALESCE(json_extract(payload_json, '$.name'), "
                "json_extract(payload_json, '$.tool_name'), '?') AS nm, "
                "COUNT(*) AS n FROM events WHERE kind='tool' "
                "GROUP BY nm ORDER BY n DESC LIMIT 20"
            ).fetchall()
            return {r["nm"]: r["n"] for r in rows}
        except Exception:  # noqa: BLE001 - 没 JSON1 / payload 不是合法 JSON
            tool_rows = c.execute(
                "SELECT payload_json FROM events WHERE kind='tool'"
            ).fetchall()
            counter: Counter = Counter()
            for row in tool_rows:
                try:
                    p = json.loads(row["payload_json"] or "{}")
                    name = p.get("name") or p.get("tool_name") or "?"
                    counter[name] += 1
                except Exception:  # noqa: BLE001
                    pass
            return dict(counter.most_common(20))

    def memory_list(self, limit: int = 200) -> list[dict]:
        """从 memory.json 读出（仅用于 Dashboard）。"""
        return []

    def trace(self, goal: str, mode: str = "react",
              meta: Optional[dict] = None) -> "_TraceCtx":
        return _TraceCtx(self, goal, mode, meta)


class _TraceCtx:
    def __init__(self, rec: TraceRecorder, goal: str,
                 mode: str, meta: Optional[dict]):
        self.rec = rec
        self.goal = goal
        self.mode = mode
        self.meta = meta or {}
        self.rid: Optional[str] = None
        self.final_answer = ""
        self.status = "success"

    def __enter__(self) -> "_TraceCtx":
        self.rid = self.rec.begin_run(self.goal, self.mode, self.meta)
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if exc is not None:
            self.status = "failed"
            self.final_answer = f"异常：{exc}"
        self.rec.end_run(self.rid or "", self.final_answer, self.status)

    def event(self, kind: str, payload: dict) -> None:
        self.rec.record(self.rid, kind, payload)

    def set_final(self, text: str) -> None:
        self.final_answer = text


def _row_to_run(r: sqlite3.Row) -> dict:
    return {
        "id": r["id"], "goal": r["goal"], "mode": r["mode"],
        "final_answer": r["final_answer"] or "",
        "started_at": r["started_at"],
        "finished_at": r["finished_at"],
        "total_steps": r["total_steps"] or 0,
        "tool_calls": r["tool_calls"] or 0,
        "status": r["status"],
        "meta": json.loads(r["meta_json"] or "{}"),
        # pid / heartbeat_at 是老库没有的列（_migrate_columns 补的），
        # 用 keys() 兜一下，别为了可观测性把一个老库读崩
        "pid": r["pid"] if "pid" in r.keys() else None,
        "heartbeat_at": r["heartbeat_at"] if "heartbeat_at" in r.keys() else None,
    }
