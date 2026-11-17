"""跨进程共享的通知收件箱；阅读、处理和归档分别记录。"""
from __future__ import annotations

import json
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

CATEGORIES = frozenset({"reminder", "task", "system", "email"})
TARGETS = frozenset({"today", "runs", "settings", "voice", "memory", "state", "health", "config", "inbox"})


class NotificationStore:
    def __init__(self, path: str | Path):
        self.path = Path(path)

    @contextmanager
    def _connection(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=5)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("""CREATE TABLE IF NOT EXISTS notifications (
                id TEXT PRIMARY KEY, category TEXT NOT NULL, title TEXT NOT NULL,
                body TEXT NOT NULL, source TEXT NOT NULL, target TEXT NOT NULL,
                metadata TEXT NOT NULL, created_at REAL NOT NULL, updated_at REAL NOT NULL,
                read_at REAL, handled_at REAL, archived_at REAL)""")
            conn.execute("CREATE INDEX IF NOT EXISTS notifications_recent ON notifications(created_at DESC)")
            with conn:
                yield conn
        finally:
            conn.close()

    @staticmethod
    def _item(row) -> dict:
        item = dict(row)
        item["metadata"] = json.loads(item["metadata"])
        return item

    def publish(self, title: str, body: str, *, category: str = "system",
                source: str = "桌宠", target: str = "today", key: str = "",
                metadata: dict | None = None) -> dict:
        if category not in CATEGORIES or target not in TARGETS:
            raise ValueError("通知类别或目标无效")
        nid = key or uuid.uuid4().hex
        now = time.time()
        values = (nid, category, title[:240], body[:16000], source[:120], target,
                  json.dumps(metadata or {}, ensure_ascii=False), now, now)
        with self._connection() as conn:
            conn.execute("""INSERT INTO notifications
                (id,category,title,body,source,target,metadata,created_at,updated_at)
                VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
                category=excluded.category,title=excluded.title,body=excluded.body,
                source=excluded.source,target=excluded.target,metadata=excluded.metadata,
                updated_at=CASE WHEN notifications.title!=excluded.title OR notifications.body!=excluded.body
                    THEN excluded.updated_at ELSE notifications.updated_at END,
                read_at=CASE WHEN notifications.title!=excluded.title OR notifications.body!=excluded.body
                    THEN NULL ELSE notifications.read_at END""", values)
            return self._item(conn.execute("SELECT * FROM notifications WHERE id=?", (nid,)).fetchone())

    def list(self, *, category: str = "all", status: str = "all", archived: bool = False,
             limit: int = 50, offset: int = 0) -> dict:
        if category not in CATEGORIES | {"all", "email"} or status not in {"all", "unread", "pending"}:
            raise ValueError("通知筛选无效")
        where, args = ["archived_at IS NOT NULL" if archived else "archived_at IS NULL"], []
        if category != "all":
            where.append("category=?")
            args.append(category)
        if status == "unread":
            where.append("read_at IS NULL")
        elif status == "pending":
            where.append("handled_at IS NULL")
        clause = " AND ".join(where)
        with self._connection() as conn:
            total = conn.execute("SELECT COUNT(*) FROM notifications WHERE " + clause, args).fetchone()[0]
            rows = conn.execute("SELECT * FROM notifications WHERE " + clause +
                                " ORDER BY created_at DESC,id LIMIT ? OFFSET ?",
                                (*args, min(100, max(1, limit)), max(0, offset))).fetchall()
            counts = self._counts(conn)
        return {"items": [self._item(row) for row in rows], "total": total,
                "counts": counts}

    def update(self, nid: str, action: str) -> dict | None:
        columns = {"read": ("read_at", time.time()), "unread": ("read_at", None),
                   "handle": ("handled_at", time.time()), "reopen": ("handled_at", None),
                   "archive": ("archived_at", time.time()), "restore": ("archived_at", None)}
        if action not in columns:
            raise ValueError("通知操作无效")
        column, value = columns[action]
        with self._connection() as conn:
            conn.execute(f"UPDATE notifications SET {column}=? WHERE id=?", (value, nid))
            row = conn.execute("SELECT * FROM notifications WHERE id=?", (nid,)).fetchone()
            return self._item(row) if row else None

    def handle_all(self, *, category: str = "all", status: str = "all",
                   archived: bool = False) -> list[dict]:
        """把当前范围内的待处理消息一次标为已处理（顺带标成已读）。

        返回被处理的消息摘要（id / category）—— 调用方要拿它去撤提醒闹钟。
        """
        if category not in CATEGORIES | {"all"} or status not in {"all", "pending", "unread"}:
            raise ValueError("通知筛选无效")
        where = ["archived_at IS NOT NULL" if archived else "archived_at IS NULL",
                 "handled_at IS NULL"]
        if status == "unread":
            where.append("read_at IS NULL")
        args: list = []
        if category != "all":
            where.append("category=?")
            args.append(category)
        clause = " AND ".join(where)
        now = time.time()
        with self._connection() as conn:
            # 先取得写锁，保证返回的提醒 ID 与实际更新的行属于同一快照。
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute("SELECT id, category FROM notifications WHERE " +
                                clause, args).fetchall()
            conn.execute("UPDATE notifications SET handled_at=?, "
                         "read_at=COALESCE(read_at,?) WHERE " + clause,
                         [now, now, *args])
        return [{"id": row["id"], "category": row["category"]} for row in rows]

    @staticmethod
    def _counts(conn) -> dict:
        row = conn.execute("""SELECT
            SUM(read_at IS NULL AND archived_at IS NULL) AS unread,
            SUM(handled_at IS NULL AND archived_at IS NULL) AS pending,
            SUM(archived_at IS NOT NULL) AS archived FROM notifications""").fetchone()
        return {key: int(value or 0) for key, value in dict(row).items()}

    def counts(self) -> dict:
        with self._connection() as conn:
            return self._counts(conn)

    def get(self, nid: str) -> dict | None:
        with self._connection() as conn:
            row = conn.execute("SELECT * FROM notifications WHERE id=?", (nid,)).fetchone()
            return self._item(row) if row else None

    def clear_category(self, category: str) -> None:
        if category not in CATEGORIES:
            raise ValueError("通知类别无效")
        with self._connection() as conn:
            conn.execute("DELETE FROM notifications WHERE category=?", (category,))
