"""状态管理器：封装 PetState + SaveStore + ReminderStore 的管理逻辑。

数值持久化走 yaml companion_config.persistence；事件钩子走 yaml event_hooks；
时间驱动衰减走 yaml time_decay。
"""
from __future__ import annotations

import logging
import time
import threading
from collections import deque
from pathlib import Path

from app.core.qt.qt_compat import QObject, QThread, Qt, Signal, Slot
from app.modules.reminders.service import ReminderStore
from app.core.persistence.save import SaveStore
from app.modules.pet.state import PetState, is_night
from app.modules.pet.feedback import FeedbackEvent, StateSnapshot, settle_feedback

log = logging.getLogger(__name__)


class StateManager(QObject):
    """封装 state + save_store + reminder 的生命周期管理。

    通过信号暴露事件，避免直接持有 UI 对象。
    """

    # 信号：食物过低时发出（由 UI 层接收并弹气泡）
    food_low = Signal()
    # 信号：提醒触发时转发（原始文本）
    reminder_fired = Signal(str)
    # 信号：mode 切换（由 UI 层接收并切动画）
    mode_changed = Signal(object, object)
    state_changed = Signal(object)
    feedback_applied = Signal(object, object, object, object)
    _feedback_pending = Signal()

    def __init__(self, root: Path, cfg, args, parent: QObject | None = None) -> None:
        """
        Args:
            root: 项目根目录
            cfg:  Config 对象
            args: 命令行参数（含 reset_state）
            parent: Qt 父对象
        """
        super().__init__(parent)
        self.root = root
        self.cfg = cfg

        # 路径走 yaml persistence.file，默认 data/pet_state.json
        self.save_store = SaveStore(path=None, autosave_seconds=60)
        self._last_food_warn = 0.0

        if args.reset_state:
            self.state = PetState.from_config()
            self.save_store.set_state(self.state)
        else:
            self.state = self.save_store.load()
            self.save_store.set_state(self.state)

        # 任何 state 改动都触发 mark_dirty → write_on_update 立即写（yaml 配）
        self.state.on_change = self._state_changed
        self._feedback_queue = deque()
        self._feedback_lock = threading.Lock()
        self._feedback_pending.connect(self._drain_feedback, Qt.QueuedConnection)
        self._snapshot = self.capture_snapshot()

        # mode 切换信号转发
        self.state.on_mode_change = self._forward_mode_change

        # data_file 默认是 "reminders.json"（裸文件名）；若不带路径前缀，加 data/
        rem_file = self.cfg.reminder.data_file
        if rem_file.endswith(".json") and "/" not in rem_file and "\\" not in rem_file:
            rem_path = root / "data" / rem_file
        else:
            rem_path = root / rem_file
        self.reminders = ReminderStore(rem_path)
        # 转发 reminder_triggered 信号
        self.reminders.reminder_triggered.connect(self.reminder_fired.emit)
        self._last_tick_ts: float = 0.0   # 上次状态 tick 时间：按真实 dt 推进，支持降频

    def start(self) -> None:
        """启动自动存档。"""
        self.save_store.start()

    def on_about_to_quit(self) -> None:
        """退出前最终存档。"""
        log.info("退出前最终存档")
        self._drain_feedback()
        try:
            self.save_store.write_sync(self.state)
        except Exception as e:  # noqa: BLE001
            log.warning("退出存档失败：%s", e)

    def capture_snapshot(self) -> StateSnapshot:
        if QThread.currentThread() != self.thread():
            raise RuntimeError("状态快照只能在主线程采集")
        s = self.state
        q = s.quantize()
        return StateSnapshot(s.version, time.time(), s.feeling, s.strength_food,
                             s.likability, s.exp, int(s.level), q["mood"],
                             q["satiety"], q["favor"], q["level"])

    def latest_snapshot(self) -> StateSnapshot:
        """工作线程只读取已采集的不可变快照。"""
        return self._snapshot

    def _state_changed(self):
        self._snapshot = self.capture_snapshot()
        if not getattr(self, "_applying_feedback", False):
            self.save_store.mark_dirty()
        self.state_changed.emit(self._snapshot)

    def enqueue_feedback(self, event: FeedbackEvent) -> None:
        with self._feedback_lock:
            self._feedback_queue.append(event)
        self._feedback_pending.emit()

    @Slot()
    def _drain_feedback(self):
        while True:
            with self._feedback_lock:
                if not self._feedback_queue:
                    break
                event = self._feedback_queue.popleft()
            self.apply_feedback(event)

    def apply_feedback(self, event: FeedbackEvent, *, now=None):
        if QThread.currentThread() != self.thread():
            raise RuntimeError("反馈只能在主线程应用")
        from app.core.configuration.companion_config import companion_config as cfg
        now = time.time() if now is None else now
        s = self.state
        before = self.capture_snapshot()
        self._applying_feedback = True
        try:
            delta = settle_feedback(s, event, cfg, now=now)
        finally:
            self._applying_feedback = False
        if delta.reason in ("duplicate", "expired"):
            return delta
        # 回执和状态同一次原子替换；失败仍保留内存回执，后续保存重试不重新加奖。
        self.save_store._dirty = True
        try:
            self.save_store.write_sync(s)
        except Exception:
            log.exception("反馈存档失败，等待自动保存重试")
        self._snapshot = self.capture_snapshot()
        self.feedback_applied.emit(event, delta, before, self._snapshot)
        return delta

    def state_tick_once(self, is_sleeping: bool = False) -> None:
        """按真实流逝时间推进状态（衰减 + 跨夜）。

        按上次 tick 的实际间隔传 dt；长时间休眠最多计入 60 秒。
        """
        now = time.time()
        if not self._last_tick_ts:
            dt = 1.0
        else:
            # 间隔上限 60s：避免首次 tick、或长时间休眠后一次性衰减过多
            dt = min(max(now - self._last_tick_ts, 0.0), 60.0)
        self._last_tick_ts = now
        self.state.tick(
            dt_seconds=dt,
            is_night=is_night(now),
            sleeping=is_sleeping,
            now=now,
        )
        # 指标过低 → 发出 food_low 信号（节流 60s）
        if (self.state.strength_food < self.state.food_low
                and self._last_food_warn + 60 < now):
            self.food_low.emit()
            self._last_food_warn = now

    def on_care_requested(self, *, feed: bool = False) -> None:
        """照料走同一反馈账本：冷却、每日配额，不发任务经验。"""
        import uuid
        from app.core.configuration.companion_config import companion_config
        now = time.time()
        last = self.state.feedback_ledger.get("last_care")
        if last is not None and now - last < companion_config.feedback_limits.care_interval_seconds:
            return
        rid = uuid.uuid4().hex
        self.apply_feedback(FeedbackEvent(rid, rid, "care_feed" if feed else "care_interact",
                                          "care", now))

    def on_eat_requested(self) -> None:
        self.on_care_requested(feed=True)

    def _forward_mode_change(self, old, new) -> None:
        """转发 mode 切换信号。"""
        self.mode_changed.emit(old, new)
