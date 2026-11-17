"""Bound SQLite checkpoint history while retaining recoverable latest states."""
from __future__ import annotations


async def retain_checkpoints(saver, thread_id: str, keep: int = 32,
                             max_bytes: int = 8 * 1024 * 1024) -> None:
    """Called between runs, under the agent run lock, never during graph writes.

    Each namespace retains at least its newest complete snapshot and associated
    pending writes (including interrupts). SQLite saver stores full channel
    values, so retained snapshots do not need deleted parents to resume.
    """
    await saver.setup()
    async with saver.lock, saver.conn.cursor() as cur:
        try:
            await cur.execute("BEGIN IMMEDIATE")
            await cur.execute(
                "SELECT checkpoint_ns, checkpoint_id, LENGTH(checkpoint) + LENGTH(metadata) "
                "FROM checkpoints WHERE thread_id = ? ORDER BY checkpoint_ns, checkpoint_id DESC",
                (thread_id,))
            rows = await cur.fetchall()
            counts, sizes = {}, {}
            for namespace, checkpoint_id, size in rows:
                count = counts.get(namespace, 0)
                used = sizes.get(namespace, 0)
                if count == 0 or (count < max(1, keep) and used + (size or 0) <= max_bytes):
                    counts[namespace] = count + 1
                    sizes[namespace] = used + (size or 0)
                else:
                    # Delete paired writes, never another thread/namespace's state.
                    await cur.execute(
                        "DELETE FROM writes WHERE thread_id=? AND checkpoint_ns=? AND checkpoint_id=?",
                        (thread_id, namespace, checkpoint_id))
                    await cur.execute(
                        "DELETE FROM checkpoints WHERE thread_id=? AND checkpoint_ns=? AND checkpoint_id=?",
                        (thread_id, namespace, checkpoint_id))
            # Detach only references whose parent was removed in this transaction.
            await cur.execute(
                "UPDATE checkpoints SET parent_checkpoint_id=NULL WHERE thread_id=? "
                "AND parent_checkpoint_id IS NOT NULL AND NOT EXISTS "
                "(SELECT 1 FROM checkpoints AS parent WHERE parent.thread_id=checkpoints.thread_id "
                "AND parent.checkpoint_ns=checkpoints.checkpoint_ns "
                "AND parent.checkpoint_id=checkpoints.parent_checkpoint_id)", (thread_id,))
            await saver.conn.commit()
        except BaseException:
            await saver.conn.rollback()
            raise
