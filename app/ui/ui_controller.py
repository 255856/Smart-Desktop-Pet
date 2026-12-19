"""UI 控制器：封装所有 UI 窗口管理和信号连接。"""
from __future__ import annotations

import logging
import json
import time
from pathlib import Path

from app.core.qt.qt_compat import QObject, QTimer, Signal
from .chat_window import ChatWindow
from .desktop_voice import DesktopVoice
from .companion_modes import CompanionModes, REST
from app.ui.pet_window import PetWindow
from app.modules.pet.state_manager import StateManager
from app.modules.pet.state import is_night
from app.core.qt.tray import TrayController

log = logging.getLogger(__name__)


def _is_under(path: Path, base: Path) -> bool:
    """path 是不是 base 下面的（防目录穿越）。"""
    try:
        Path(path).resolve().relative_to(Path(base).resolve())
        return True
    except (ValueError, OSError):
        return False


def _attr(obj, name: str, default=None):
    """取实例属性。

    PySide6 的 QObject 在 ``__init__`` 没被调用时，普通 getattr 会抛
    RuntimeError（而不是 AttributeError），拿不到默认值。
    """
    try:
        return object.__getattribute__(obj, name)
    except AttributeError:
        return default


class UIController(QObject, DesktopVoice, CompanionModes):
    """封装所有 UI 窗口管理和信号连接。"""

    # 口型同步信号桥（TTS 工作线程 emit，自动 queued 到主线程）
    _lipSyncChanged = Signal(bool)

    def __init__(self, root: Path, cfg, state_mgr: StateManager,
                 pet: PetWindow, tts, brain, motion,
                 parent: QObject | None = None) -> None:
        """
        Args:
            root: 项目根目录
            cfg: Config 对象
            state_mgr: StateManager 实例
            pet: PetWindow 实例
            tts: TTS 实例
            brain: BrainController 实例
            motion: MotionController 实例
            parent: Qt 父对象
        """
        super().__init__(parent)
        self.root = root
        self.cfg = cfg
        self.state_mgr = state_mgr
        self.state = state_mgr.state
        from app.modules.chat.runtime_service import ChatRuntimeService
        from app.agents.runtime.outcomes import reduce_run_outcome, to_feedback
        self.runtime_service = ChatRuntimeService(
            snapshot_provider=state_mgr.latest_snapshot,
            feedback=lambda context, events: state_mgr.enqueue_feedback(
                to_feedback(reduce_run_outcome(context, list(events)), context)))
        state_mgr.feedback_applied.connect(self._on_feedback_applied)
        self._care_scene = ""
        state_mgr.state_changed.connect(self._on_state_expression)
        self.pet = pet
        self.tts = tts
        self.brain = brain
        self.runtime_service.agent_factory = self._create_web_agent
        self.motion = motion
        from app.modules.notifications.repository import NotificationStore
        self.notifications = NotificationStore(root / "data" / "notifications.db")
        self.pet.companion_snapshot_fn = self._companion_snapshot
        self.pet.notification_summary_fn = lambda: self.notifications.list(limit=3)
        # 开发者模式开关：dashboard / chat_window 可查 —— 默认关闭，
        # 面板的 _set_developer_mode emit developer_mode_changed 会在 _on_developer_mode_changed 同步过来
        self.developer_mode = False
        self._chat_window = None
        # 端口探测 worker（等 demo / trace 子进程就绪）—— 保留引用防 GC
        self._port_waiter = None
        self._last_food_warn = 0.0

        # 设置中枢：读写 settings.json + 把改动应用到运行中的桌宠。
        # 控制台（浏览器）改设置走它 —— 主程序开本地控制端口接请求。
        from app.core.configuration.pet_settings import SettingsService
        from app.core.configuration.settings_store import SettingsStore as _SS
        # 启动时用 settings.json 里的 activitywatch 值覆盖 cfg
        try:
            from app.core.configuration.settings_store import SettingsStore
            _store_pre = SettingsStore()
            for _key, _attr, _cast in (
                    ("activitywatch_enabled", "enabled", bool),
                    ("activitywatch_server_url", "server_url", str),
                    ("activitywatch_lookback", "proactive_lookback_minutes", int),
                    ("activitywatch_max_events", "proactive_max_events", int)):
                if _store_pre.get(_key) is not None:
                    setattr(cfg.activitywatch, _attr,
                            _cast(_store_pre.get(_key)))
        except Exception:
            log.exception("apply stored aw cfg")
        self.settings_store = _SS()
        self.pet.appearance_selected = self._on_live2d_item_activated
        self.pet.appearance_ready = self._on_appearance_ready
        self.settings = SettingsService(self.settings_store, cfg=self.cfg,
                                        project_root=root)
        self.settings.apply_hook = self._apply_settings_changed
        from app.ui.theme_manager import install_theme
        self.theme_manager = install_theme(self.settings_store.get("ui_theme", "system"))
        self.pet.food_money_fn = lambda: self.state.money
        self.pet.pet_name_fn = lambda: self.cfg.character.name

        # 真实升级(EXP 累积)回调:气泡祝贺 + 解锁提示
        # dev mode 拖 slider 走的路径不触发这里,只有真实升级才祝贺
        try:
            prev = getattr(self.state, "on_level_up", None)
            def _level_up_bridge(new_lv: int) -> None:
                if prev is not None:
                    try:
                        prev(new_lv)
                    except Exception:  # noqa: BLE001
                        pass
                self._on_pet_level_up(new_lv)
            self.state.on_level_up = _level_up_bridge
        except Exception:  # noqa: BLE001
            log.debug("接 on_level_up 失败(非致命)", exc_info=True)

        # 优先使用 ICO 文件（多尺寸，任务栏显示效果最佳）
        ico_path = root / "assets" / "icon.ico"
        if ico_path.is_file():
            tray_icon = ico_path
        else:
            tray_icon = root / "assets" / "icon.ico"
        self.tray = TrayController(
            app_name=f"{self.cfg.character.name} · 桌面宠物",
            icon_path=tray_icon,
        )

        self._wire_all_signals()

        self._init_model_config_ui()
        self._setup_lipsync()
        # 启动时应用 settings.json 里保存的窗口类设置（缩放/透明度/置顶/随机开关）
        self._apply_stored_window_settings()
        self._restore_live2d_appearance()
        # 控制服务：控制台（浏览器）改设置走它
        self._start_control_server()
        # 闲置 30 分钟 / 深夜时段的 Live2D 场景
        self._setup_env_scenes()
        from .desktop_hotkeys import DesktopHotkeys
        self.hotkeys = DesktopHotkeys(self._cancel_hold)
        self._bind_hotkeys()
        self._init_modes()
        self.tray.act_pause_wake.triggered.connect(self._configure_wake)
        self._configure_wake()

    #  控制服务
    def _start_control_server(self) -> None:
        """开本地控制端口：控制台改设置 / 驱动桌宠动作都走它。

        HTTP 线程不能直接碰 Qt 控件（会崩）—— 所有 handler 都经
        ``_main_call`` 投递回主线程执行。
        """
        try:
            from app.core.pet_control import PetControlServer
            from app.core.qt.main_thread import MainThreadInvoker
            self._main_invoker = MainThreadInvoker(self)
            self.control_server = PetControlServer(
                get_settings=lambda: self._main_call(self._settings_payload),
                get_schema=lambda: self._main_call(self.settings.schema),
                get_secret=lambda key: self._main_call(self._settings_secret, key),
                update_settings=self._update_settings,
                get_appearance=lambda: self._main_call(self._control_appearance),
                list_avatars=lambda: self._main_call(self._control_avatars),
                do_action=lambda action, params: self._main_call(
                    self._control_action, action, params),
                chat_submit=lambda thread, text, request: self.runtime_service.submit(
                    thread, text, request_id=request),
                chat_run=self.runtime_service.get_run,
                chat_cancel=self.runtime_service.cancel,
                chat_state=self.runtime_service.get_state,
            )
            self.control_server.start()
        except Exception:  # noqa: BLE001
            log.exception("桌宠控制服务启动失败")

    def _create_web_agent(self, thread_id):
        # 工厂仍由应用主线程读取角色与配置，模型工作在服务线程执行。
        agent = self._main_call(lambda: self.brain.create_agent(thread_id=thread_id))
        def confirm(call_id, name, args):
            from app.agents.runtime.events import current_run_context
            context = current_run_context.get()
            def window():
                self._show_chat_window()
                return self._chat_window
            cw = self._main_call(window)
            return cw._confirm_dangerous_tool(name, json.dumps(args, ensure_ascii=False),
                cancel_check=lambda: context is None or self.runtime_service.is_cancelled(context.run_id))
        agent.on_confirm_needed(confirm)
        return agent

    def _update_settings(self, changes: dict) -> dict:
        """改设置：落盘在当前线程，应用回主线程（碰 Qt 的活儿）。"""
        prepared = self.settings.prepare(changes)
        if not prepared["accepted"]:
            result = {"ok": prepared["ok"], "applied": [],
                      "rejected": prepared["rejected"],
                      "skipped": prepared["skipped"], "restart": []}
            if prepared.get("error"):
                result["error"] = prepared["error"]
            return result
        try:
            self._main_call(self.settings.apply, prepared["accepted"])
        except Exception as e:  # noqa: BLE001
            log.exception("应用设置失败")
            return {"ok": False, "applied": [], "rejected": prepared["rejected"],
                    "skipped": prepared["skipped"], "restart": [],
                    "error": str(e)}
        return {"ok": prepared["ok"],
                "applied": sorted(prepared["accepted"].keys()),
                "rejected": prepared["rejected"],
                "skipped": prepared["skipped"],
                "restart": prepared["restart"]}

    def _refresh_tray_visibility(self) -> None:
        """桌宠可见时只给「隐藏」，不可见时只给「显示」。"""
        tray = getattr(self, "tray", None)
        if tray is None:
            return
        visible = self.pet.isVisible()
        tray.act_show.setEnabled(not visible)
        tray.act_hide.setEnabled(visible)

    def _main_call(self, fn, *args, **kwargs):
        """把调用丢回主线程执行（Qt 控件只能主线程碰）。"""
        invoker = getattr(self, "_main_invoker", None)
        if invoker is None:
            return fn(*args, **kwargs)
        return invoker.call(lambda: fn(*args, **kwargs))

    @property
    def control_url(self) -> str:
        """控制服务地址（控制台连它）。"""
        srv = getattr(self, "control_server", None)
        return srv.url() if srv is not None else ""

    #  信号连接
    def _wire_all_signals(self) -> None:
        self.pet.quit_requested.connect(self._quit)
        self.tray.act_quit.triggered.connect(self._quit)
        self.tray.act_hide.triggered.connect(self.pet.hide)
        self.tray.act_show.triggered.connect(self.pet.show)
        self.tray.act_chat.triggered.connect(self._show_chat_window)
        self.tray.act_quick.triggered.connect(self._quick_input)
        self.tray.act_temporary.triggered.connect(self._open_temporary)
        self.pet.composer_requested.connect(self._stage_composer)
        self.tray.act_stop.triggered.connect(self._stop_reply)
        self.tray.act_silence.triggered.connect(self._silence)
        self.pet.mic_pressed.connect(self._desktop_press)
        self.pet.mic_released.connect(self._desktop_release)
        self.pet.stop_requested.connect(self._stop_reply)
        self.tray.act_inbox.triggered.connect(self._open_inbox)
        self.tray.act_console.triggered.connect(self._open_dashboard)
        self.tray.act_demo.triggered.connect(self._open_demo)
        self.tray.act_trace.triggered.connect(self._open_trace)
        self.tray.act_memory.triggered.connect(self._show_memory_popup)
        # 托盘的「显示桌宠」「隐藏桌宠」按当前可见性互斥
        self.pet.visibility_changed.connect(self._refresh_tray_visibility)
        self._refresh_tray_visibility()

        self.pet.open_settings_requested.connect(self._show_settings)
        self.pet.scale_changed.connect(self._on_pet_scale_changed)
        self.pet.chat_requested.connect(self._show_chat_window)
        self.pet.inbox_requested.connect(self._open_inbox)
        self.pet.reaction_requested.connect(
            lambda _: self.state_mgr.on_care_requested())
        self.pet.eat_requested.connect(self._on_eat_requested)
        self.pet.food_selected.connect(self._on_food_selected)
        for signal in (self.pet.reaction_requested, self.pet.pat_requested, self.pet.drag_finished):
            signal.connect(self._note_interaction)
        self.pet.chat_input_edited.connect(self._prepare_desktop_chat)
        self.pet.chat_input_sent.connect(self._on_quick_chat_sent)
        self.pet.game_requested.connect(self._on_game_requested)
        self.pet.checkin_requested.connect(self._on_checkin)
        self.pet.checkin_status_fn = lambda: self.state.has_checked_in_today()
        self._gomoku_window = None
        self._werewolf_window = None
        self._xiangqi_window = None
        self._chat_thinking = False
        self._xiangqi_thinking = False

        self.state_mgr.food_low.connect(self._on_food_low)
        self.state_mgr.reminder_fired.connect(self._on_reminder_triggered)

        # 闹钟 / 倒计时到点的统一出口：置顶窗 + 循环提示音 + TTS 播报
        from app.ui.alarm_window import AlarmPresenter
        self.alarm = AlarmPresenter(speak_fn=self._speak_alarm)
        self._alarm_notification_id = None
        self.alarm.fired.connect(self._record_alarm_notification)
        self.alarm.confirmed.connect(self._ack_alarm_notification)
        self.alarm.deferred.connect(self._ack_alarm_notification)

        from app.core.qt.qt_compat import QApplication
        at_quit = QApplication.instance()
        if at_quit is not None:
            at_quit.aboutToQuit.connect(self._on_about_to_quit)

        # countdown 到点走的是 brain 的通道（后台线程触发），和提醒汇到一处
        if hasattr(self.brain, "alarm_fired"):
            self.brain.alarm_fired.connect(self._on_alarm_fired)

        self.brain.bubble_requested.connect(self.pet.show_bubble)
        # clear_bubble 工具需要一条真能把气泡收掉的通道
        hide = getattr(self.pet, "hide_bubble", None) or \
            getattr(self.pet, "_hide_bubble", None)
        if callable(hide) and hasattr(self.brain, "bubble_cleared"):
            self.brain.bubble_cleared.connect(hide)
        self.brain.remark_ready.connect(self._on_proactive_remark)
        if self.brain.proactive is not None:
            self.brain.proactive.environment_provider = self._proactive_environment
        if hasattr(self.brain, "emotion_hint"):
            self.brain.emotion_hint.connect(self._on_proactive_emotion)

    #  状态 / 业务
    def _on_food_low(self) -> None:
        """食物过低时弹气泡提醒。"""
        proactive = getattr(self.brain, "proactive", None)
        if proactive is None or not proactive._policy("hunger").allowed:
            return
        proactive.record_display("hunger")
        self.pet.show_bubble("我饿了喵~ 想吃点东西！")

    def _on_reminder_triggered(self, text: str) -> None:
        """提醒到点（add_reminder）。走闹钟通道：置顶窗 + 提示音 + 播报。"""
        log.info("提醒触发：%s", text)
        self._fire_alarm(text, kind="⏰ 闹钟到点")

    def _on_alarm_fired(self, text: str, kind: str = "⏰ 倒计时结束") -> None:
        """countdown 到点（后台线程经 brain 信号转上来）。"""
        log.info("倒计时到点：%s", text)
        self._fire_alarm(text, kind=kind)

    def _on_developer_mode_changed(self, enabled: bool) -> None:
        """开发者模式开关变化。"""
        log.info("developer mode = %s", enabled)
        self.developer_mode = bool(enabled)

    def _on_tool_level_changed(self) -> None:
        """等级变化后刷新工具可见性(LLM 每次调用动态读 level_provider,
        这里只做日志 + 解锁对话框若开着实时刷新)。"""
        lvl = int(getattr(self.state, "level", 1) or 1)
        log.info("桌宠等级变化 → Lv.%d (工具可见集下轮刷新)", lvl)
        # chat_window 若开着工具解锁对话框,关掉让它重开读新等级(简化处理)
        cw = self._chat_window
        if cw is not None:
            try:
                cw._on_dev_level_changed(lvl)
            except Exception:  # noqa: BLE001
                pass

    def _on_pet_level_up(self, new_level: int) -> None:
        """真实升级(EXP 累积) → 桌宠气泡祝贺 + 刷 UI。

        跟 dev mode 手动拖 level slider 区分:那条不走 on_level_up 回调。
        """
        try:
            from app.agents.tools._unlock import UNLOCK_CELEBRATE, UNLOCK_REWARDS
            msg = UNLOCK_CELEBRATE.get(int(new_level), "")
            title = UNLOCK_REWARDS.get(int(new_level), "")
            if not msg:
                msg = f"主人,我已经 Lv.{new_level} 了!"
            if title:
                msg = f"{msg}\n[解锁 {title}]"
            self._publish_notification(
                f"成长到 Lv.{new_level}", msg, target="state", key=f"pet:level:{new_level}")
            if self._setting("notification_quiet", False):
                return
            # 通过桌宠气泡 + TTS 播报
            try:
                self.pet.show_bubble(msg)
            except Exception:  # noqa: BLE001
                log.debug("气泡显示失败(非致命)", exc_info=True)
            try:
                if self.tts is not None and getattr(self.cfg.character, "tts_enabled", False):
                    self.tts.speak(msg)
            except Exception:  # noqa: BLE001
                log.debug("祝贺 TTS 播报失败(非致命)", exc_info=True)
            log.info("桌宠升级至 Lv.%d,已发祝贺", new_level)
        except Exception as e:  # noqa: BLE001
            log.warning("_on_pet_level_up 失败: %s", e)

    def _fire_alarm(self, text: str, kind: str = "⏰ 提醒") -> None:
        """到点提醒的统一处理：气泡 + 置顶窗 + 提示音 + 系统通知。"""
        if getattr(self, "_privacy", False):
            self._record_alarm_notification(text, kind)
            return
        self.pet.show_bubble(f"{kind}：{text}")
        anim = getattr(self.pet, "animator", None)
        if anim is not None and hasattr(anim, "trigger_scene"):
            try:
                anim.trigger_scene("reminder")
            except Exception:  # noqa: BLE001
                log.debug("reminder 动画触发失败", exc_info=True)
        alarm = getattr(self, "alarm", None)
        if alarm is not None:
            # speak=True：让桌宠朗读提醒内容
            alarm.fire(text, kind=kind, sound=bool(self._setting("reminder_sound", True)),
                       speak=bool(self._setting("reminder_speech", True)))
        else:
            self._record_alarm_notification(text, kind)
        # 系统通知（桌宠自己的置顶窗已是可靠通道，失败也无所谓）
        from app.core.qt import toast
        toast.show(kind, text)

    def _speak_alarm(self, text: str) -> None:
        """闹钟播报。TTS 不可用就只留提示音，不报错打扰主人。"""
        if not getattr(self.cfg.character, "voice_service_enabled", True):
            return
        tts = getattr(self, "tts", None)
        if tts is None:
            return
        try:
            tts.speak(text)
        except Exception:  # noqa: BLE001
            log.warning("闹钟 TTS 播报失败", exc_info=True)

    def _on_eat_requested(self) -> None:
        """吃饭：涨饱食度 + 体力 + 心情。"""
        if self.state_mgr.on_eat_requested() is False:
            self.pet.show_bubble("刚刚吃过啦，等一会儿再喂吧。")
            return
        self.pet.show_bubble("吃饱啦~ 好满足！")

    def _on_food_selected(self, name: str) -> None:
        """右键投喂具体食物：按 foods.json 价格扣金币并应用数值变化。

        图片贴纸 / desc 气泡由 PetWindow 负责；这里只改状态（兜底，PetWindow 已预检）。
        金币不足或找不到食物时退回通用吃饭。
        """
        items = getattr(self.brain, "items", None)
        item = items.by_name(name) if items is not None else None
        if item is None:
            log.warning("投喂未找到食物：%s，退回通用吃饭", name)
            self.state_mgr.on_eat_requested()
            return
        from app.modules.pet.works import apply_food
        if apply_food(self.state, item, free=False):
            # 投喂本身是陪伴：额外一点心情；好感已在 apply_food 内按每日上限处理
            self.state_mgr.on_care_requested()
            self._note_interaction()
            self.pet._animate("play_eat")
            log.info("购买投喂「%s」：%s", name, self.state.stats_summary())
        else:
            self._pet_speak("金币不足，先去玩小游戏或签到赚金币吧～")

    #  小游戏 / 每日签到
    def _on_game_requested(self, game_id: str) -> None:
        """右键「小游戏」入口。"""
        if game_id == "gomoku":
            self._show_gomoku()
        elif game_id == "werewolf":
            self._show_werewolf()
        elif game_id == "xiangqi":
            self._show_xiangqi()
        else:
            log.warning("未知小游戏：%s", game_id)

    def _show_werewolf(self) -> None:
        """打开狼人杀窗口（标准 9 人局，桌宠当主持人上帝）。"""
        from app.ui.games.werewolf_window import WerewolfWindow
        ww = self._werewolf_window
        if ww is None or not ww.isVisible():
            enable_llm = bool(self.cfg.has_api_key())
            pet_name = getattr(self.cfg.character, "name", "桌宠") or "桌宠"
            ww = WerewolfWindow(
                llm_cfg=self.cfg.llm, enable_llm=enable_llm,
                player_name="你", pet_name=pet_name,
                voices=getattr(self.cfg.character, "voices", []),
                chat_cfg=self.cfg.chat)
            ww.host_spoke.connect(self._on_werewolf_host)
            ww.speak_line.connect(self._on_ww_speak_line)
            ww.game_finished.connect(self._on_werewolf_finished)
            ww.game_session_active.connect(self._on_game_session)
            ww.show()
            self._werewolf_window = ww
        else:
            ww.raise_()
            ww.activateWindow()

    def _on_werewolf_host(self, text: str, voice: str = "") -> None:
        # 主持人（桌宠）台词：气泡 + TTS；voice 非空时用指定音色
        self._pet_speak(text, duration_ms=5000, voice=voice)

    def _on_ww_speak_line(self, text: str, voice: str) -> None:
        # NPC 发言朗读：按该角色配音音色合成（无气泡）
        if not voice or self.tts is None:
            return
        profile = self._voice_profile_by_name(voice)
        if profile is not None:
            try:
                self.tts.speak_as(text, profile)
            except Exception:
                log.warning("NPC 朗读失败：%s", text)

    def _voice_profile_by_name(self, name: str):
        for v in getattr(self.cfg.character, "voices", []) or []:
            if getattr(v, "name", "") == name:
                return v
        return None

    def _on_werewolf_finished(self, result: dict) -> None:
        # 胜 30 金币、负/参与 5 金币
        amount = 30 if result.get("player_won") else 5
        granted = self.state.add_game_reward(amount) if amount else 0
        self.state_mgr.on_care_requested()
        if granted:
            self.pet.show_bubble(f"本局金币 +{granted:.0f}", duration_ms=2500)
        self._game_react("game_win" if result.get("player_won")
                         else "game_lose")
        log.info("狼人杀结束 winner=%s player_won=%s 金币 +%.0f",
                 result.get("winner"), result.get("player_won"), granted)

    def _show_gomoku(self) -> None:
        """打开五子棋窗口（重复打开复用已存在窗口）。"""
        from app.ui.games.gomoku_window import GomokuWindow
        gw = self._gomoku_window
        if gw is None or not gw.isVisible():
            gw = GomokuWindow()
            gw.game_finished.connect(self._on_gomoku_finished)
            gw.comment.connect(self._on_game_comment)
            gw.game_session_active.connect(self._on_game_session)
            gw.show()
            self._gomoku_window = gw
            self._game_enter()
        else:
            gw.raise_()
            gw.activateWindow()
        gw.set_wallet(self.state.money, self.state.game_coin_remaining())

    def _on_gomoku_finished(self, result: str, difficulty: str) -> None:
        """一局结束：按难度/结果发放金币（受每日上限约束），桌宠做反应。"""
        from app.ui.games.gomoku_window import REWARDS
        gw = self._gomoku_window
        amount = 0
        if result in ("win", "lose", "draw"):
            amount = REWARDS.get(difficulty, REWARDS["normal"]).get(result, 0)
        granted = self.state.add_game_reward(amount) if amount else 0
        if gw is not None:
            gw.set_wallet(self.state.money, self.state.game_coin_remaining())
            gw.show_reward(granted, amount > 0 and granted <= 0)
        # 和棋与落败分别触发。
        _gomoku_ev = {"win": "game_win", "lose": "game_lose",
                      "draw": "game_draw", "giveup": "game_lose"}
        self._game_react(_gomoku_ev.get(result, "game_lose"))
        self.state_mgr.on_care_requested()
        log.info("五子棋结束 result=%s difficulty=%s 金币 +%.0f",
                 result, difficulty, granted)

    def _show_xiangqi(self) -> None:
        """打开中国象棋窗口（重复打开复用已存在窗口）。"""
        from app.ui.games.xiangqi_window import XiangqiWindow
        xw = self._xiangqi_window
        if xw is None or not xw.isVisible():
            xw = XiangqiWindow()
            xw.game_finished.connect(self._on_xiangqi_finished)
            xw.comment.connect(self._on_game_comment)
            xw.pet_mood.connect(self._on_xiangqi_pet_mood)
            xw.game_session_active.connect(self._on_xiangqi_session)
            xw.show()
            self._xiangqi_window = xw
            self._game_enter()
        else:
            xw.raise_()
            xw.activateWindow()
        xw.set_wallet(self.state.money, self.state.game_coin_remaining())

    def _on_xiangqi_session(self, active: bool) -> None:
        # 直接将死、认输、重开和关窗都可能没有普通落子后的 idle 信号。
        self._on_xiangqi_pet_mood("idle")
        self._on_game_session(active)

    def _on_xiangqi_pet_mood(self, mood: str) -> None:
        """只结束象棋自己的思考，避免落子或退出打断同时进行的聊天。"""
        was_thinking = self._xiangqi_thinking
        self._xiangqi_thinking = mood == "thinking"
        if self._chat_thinking:
            return
        if self._xiangqi_thinking:
            self.pet._animate("set_thinking")
            return
        if was_thinking:
            self.pet._animate("set_idle")
        if mood and mood != "idle":
            self._apply_chat_emotion(mood)

    def _on_xiangqi_finished(self, result: str, difficulty: str) -> None:
        """一局结束：按难度/结果发放金币（受每日上限约束），桌宠做反应。"""
        from app.ui.games.xiangqi_window import REWARDS
        xw = self._xiangqi_window
        amount = 0
        # 困毙/和棋：不发金币（按 draw 处理）
        if result in ("win", "lose", "draw"):
            amount = REWARDS.get(difficulty, REWARDS["normal"]).get(result, 0)
        granted = self.state.add_game_reward(amount) if amount else 0
        if xw is not None:
            xw.set_wallet(self.state.money, self.state.game_coin_remaining())
            xw.show_reward(granted, amount > 0 and granted <= 0)
        # 困毙与和棋使用平局外观
        _xq_ev = {"win": "game_win", "lose": "game_lose",
                  "draw": "game_draw", "giveup": "game_lose",
                  "resign": "game_win",
                  "stalemate": "game_draw"}
        ev = _xq_ev.get(result)
        if ev is not None:
            self._game_react(ev)
        self.state_mgr.on_care_requested()
        log.info("象棋结束 result=%s difficulty=%s 金币 +%.0f",
                 result, difficulty, granted)

    def _on_game_comment(self, text: str) -> None:
        # 五子棋过程 / 结算解说：气泡 + TTS 朗读
        self._pet_speak(text)

    def _on_game_session(self, active: bool) -> None:
        # 进入一局→切换并保持游戏外观；关闭退出→恢复场景外观
        if active:
            self._game_enter()
        else:
            self._game_exit()

    def _game_trigger(self, scene_id: str) -> None:
        # 触发一个游戏场景外观（仅 Live2D；sprite 无场景系统，静默）
        r = getattr(self.pet, 'renderer', None)
        try:
            if r is not None and hasattr(r, 'trigger_scene'):
                r.trigger_scene(scene_id)
        except Exception as e:  # noqa: BLE001
            log.warning("游戏场景触发失败（%s）：%s", scene_id, e)

    def _game_enter(self) -> None:
        """进入游戏：保持「游戏开始」外观。"""
        self._game_trigger("game_start")

    def _game_react(self, event_id: str) -> None:
        # 胜负结算：切换到胜利/失败外观
        self._game_trigger(event_id)

    def _game_exit(self) -> None:
        """退出游戏：收起游戏外观，恢复自然。"""
        r = getattr(self.pet, 'renderer', None)
        try:
            if r is not None and hasattr(r, 'restore_scene_appearance'):
                r.restore_scene_appearance()
        except Exception as e:  # noqa: BLE001
            log.warning("游戏退出恢复外观失败：%s", e)

    def _pet_speak(self, text: str, duration_ms: int = 4000,
                   voice: str = "") -> None:
        # 非聊天场景统一发言：显示气泡，TTS 开启时朗读（口型自动同步）
        self.pet.show_bubble(text, duration_ms=duration_ms)
        if getattr(self.cfg.character, "tts_enabled", False) and self.tts is not None:
            try:
                profile = self._voice_profile_by_name(voice) if voice else None
                if profile is not None:
                    self.tts.speak_as(text, profile)
                else:
                    self.tts.speak(text)
            except Exception:
                log.warning("TTS 朗读失败：%s", text)

    def _on_checkin(self) -> None:
        """每日签到：每天一次 +100 金币。"""
        ok, reward = self.state.daily_checkin(reward=100.0)
        if ok:
            self._pet_speak(f"签到成功！金币 +{reward:.0f}，今天也要陪我玩哦～")
            trigger = getattr(self.pet.animator, "trigger_scene", None)
            if not callable(trigger) or not trigger("checkin"):
                self._pet_react(("jump", "spin", "cheek"))
            self.state_mgr.on_care_requested()
            log.info("每日签到：金币 +%.0f", reward)
        else:
            self._pet_speak("今天已经签到过啦，明天再来吧～")

    def _pet_react(self, prefer) -> None:
        """播放一个一次性动作（motion 结束自动回 idle，不影响持久表情）。"""
        anim = getattr(self.pet, "animator", None)
        if anim is None or not hasattr(anim, "play_animation"):
            return
        name = None
        opts = []
        if hasattr(anim, "get_play_options"):
            try:
                opts = [n for n, _ in anim.get_play_options()]
            except Exception:  # noqa: BLE001
                opts = []
        for cand in prefer:
            if cand in opts:
                name = cand
                break
        if name:
            try:
                anim.play_animation(name)
            except Exception as e:  # noqa: BLE001
                log.warning("桌宠动作播放失败：%s", e)

    def _on_feedback_applied(self, event, delta, before, after):
        from dataclasses import asdict
        if event.kind == "care_feed" and delta.reason == "care":
            self._note_interaction()
            self.pet._animate("play_eat")
        try:
            from app.agents.memory._companion_log import trace_outcome
            trace_outcome(
                thread_id=event.root_run_id, outcome=event.kind, tool="",
                feeling_delta=after.mood-before.mood, food_delta=after.satiety-before.satiety,
                favor_delta=after.favor-before.favor, exp_delta=after.exp-before.exp,
                level_before=before.level, level_after=after.level,
                success=event.kind == "task_success", root_run_id=event.root_run_id,
                reason=delta.reason, state_before=asdict(before), state_after=asdict(after))
        except Exception:
            log.exception("反馈追踪写入失败")

    def _on_proactive_remark(self, text: str) -> None:
        """主动发言回调。"""
        text = str(text or "").strip()
        if not text:
            return
        if getattr(self, "_privacy", False):
            return
        log.info("收到主动发言")
        cw = self._chat_window
        if cw is not None:
            cw.append_proactive(text)
        else:
            from app.modules.chat.chat_store import ChatStore, SHARED_BUCKET
            ChatStore(data_file=Path(self.root) / "data/chat_history.db",
                      legacy_json=None, character_name=SHARED_BUCKET).add("assistant", text)
        self.pet.show_bubble(text)
        self.runtime_service.publish_proactive(text)
        if self.cfg.character.tts_enabled:
            self.tts.speak(text)

    def _on_state_expression(self, snapshot):
        target = self.pet._map_state_to_emotion(snapshot.quantize())
        if target:
            self.pet._animate("set_state_emotion", target)
        scene = snapshot.care_scene(self._care_scene)
        if scene != self._care_scene:
            self._care_scene = scene
            if scene and not self._privacy:
                self.pet._animate("trigger_scene", scene)

    def _proactive_environment(self):
        cw = getattr(self, "_chat_window", None)
        service = _attr(self, "runtime_service")
        return {"dnd": bool(self._setting("notification_quiet", False) or self._quiet_for_remark()),
                "chatting": bool((cw and getattr(cw, "_generating", False))
                                 or (service and service.is_active())),
                "focus": bool(getattr(self, "_focus_active", False))}

    def _on_chat_reply_ready(self, text: str, emotion, tts_enabled: bool) -> None:
        """聊天结束回调：触发聊天情绪场景 + 可选 TTS（仅在流式期间没 speak 时才 speak 整段）。"""
        log.info("chat reply ready: %d chars / %s tts=%s", len(text or ""), emotion, tts_enabled)
        self._apply_chat_emotion(emotion)
        if tts_enabled and self.tts is not None:
            # 流式期间 chat_window 已按句 speak 过；这里补播剩余尾部
            cw = getattr(self, "_chat_window", None)
            if cw is None:
                self.tts.speak(text)
            else:
                spoken = getattr(cw, "_tts_spoken_chars", 0)
                if spoken < len(text):
                    self.tts.speak(text)

    def _apply_chat_emotion(self, emotion) -> None:
        """聊天 / 主动搭话情绪 → 触发对应聊天情绪场景；未知情绪回退直接切表情。"""
        ev = str(getattr(emotion, "value", emotion)).lower()
        anim = getattr(self.pet, "animator", None)
        if anim is None:
            return
        try:
            anim.set_chat_emotion(ev)
        except Exception as e:  # noqa: BLE001
            log.warning("切聊天表情失败：%s", e)

    def _on_proactive_emotion(self, emotion) -> None:
        """主动搭话携带的情绪：复用聊天情绪场景。"""
        self._apply_chat_emotion(emotion)

    def _setup_env_scenes(self) -> None:
        self._idle_since = time.time()
        self._in_idle_lonely = False
        self._in_late_night = False
        self._env_scene_timer = QTimer(self)
        self._env_scene_timer.setInterval(30_000)  # 30 秒检查一次
        self._env_scene_timer.timeout.connect(self._check_env_scenes)
        self._env_scene_timer.start()

    def _note_interaction(self, *_args):
        self._idle_since = time.time()
        if self._in_idle_lonely:
            self._in_idle_lonely = False
            self.pet._animate("end_idle_scene")

    def _check_env_scenes(self) -> None:
        anim = getattr(self.pet, "animator", None)
        if self._privacy or anim is None or not hasattr(anim, "trigger_scene"):
            return
        try:
            if getattr(anim, "is_sleeping", lambda: False)():
                return
            if getattr(anim, "is_expression_busy", lambda: False)():
                return
            now = time.time()
            last = max(self._idle_since, float(getattr(self.state, "_last_interact_ts", 0.0) or 0.0))
            # 30 分钟未互动
            if now - last >= 1800:
                if not self._in_idle_lonely:
                    self._in_idle_lonely = bool(anim.trigger_scene("idle_lonely"))
            elif self._in_idle_lonely:
                self._in_idle_lonely = False
                anim.end_idle_scene()
            # 深夜时段（22:00–6:00）
            if is_night(now):
                if not self._in_late_night:
                    self._in_late_night = True
                    anim.trigger_scene("late_night")
            elif self._in_late_night:
                self._in_late_night = False
                anim.restore_scene_appearance()
        except Exception:  # noqa: BLE001
            log.exception("环境场景检查失败")

    def _on_streaming_chunk(self, text: str) -> None:
        """流式输出增量：同步显示到桌宠头顶气泡。"""
        if text and self._chat_thinking:
            self._on_thinking_stopped()
        self.pet.show_streaming_bubble(text)
        # TTS 关闭时按文字节奏张嘴（开了 TTS 等引擎信号，避免对不上口型）
        if not getattr(self.tts, "enabled", True):
            self._stream_talking = True
            self._update_talking()

    def _on_streaming_done(self) -> None:
        """流式输出结束：隐藏或延迟隐藏桌宠气泡。"""
        self._stream_talking = False
        self._update_talking()
        self.pet.stop_streaming_bubble()
        if getattr(self, "_wake", None):
            cw = self._chat_window
            follow = self._hands_free and cw is not None and getattr(cw, "allow_follow_up", False)
            self._resume_wake(follow)

    def _setup_lipsync(self) -> None:
        self._tts_talking = False
        self._stream_talking = False
        # TTS 工作线程回调 → 本信号桥 → queued 到主线程（不能用 QTimer.singleShot）
        # 信号只 connect 一次（TTS 热切换会重进本方法）
        if not getattr(self, "_lipsync_wired", False):
            self._lipSyncChanged.connect(self._set_tts_talking)
            self._lipsync_wired = True
        if hasattr(self.tts, "on_speak_start"):
            # TTS 工作线程调 on_speak_start()/on_speak_end()（无参）
            self.tts.on_speak_start = lambda: self._lipSyncChanged.emit(True)
            self.tts.on_speak_end = lambda: self._lipSyncChanged.emit(False)

    def _set_tts_talking(self, on: bool) -> None:
        if not on:
            self._echo_until = time.monotonic() + .45
        self._tts_talking = bool(on)
        self._update_talking()

    def _update_talking(self) -> None:
        on = getattr(self, "_tts_talking", False) or \
            getattr(self, "_stream_talking", False)
        set_talking = getattr(self.pet.animator, "set_talking", None)
        if callable(set_talking):
            set_talking(bool(on))

    def _on_thinking_started(self) -> None:
        """模型开始思考：桌宠播放 think/think_2 动画。"""
        self._note_interaction()
        self._pause_wake()
        cw = self._chat_window
        if cw is not None and cw._mic_busy is True:
            # 文字已先发出，丢弃按键录音和排队中的旧转写。
            cw.cancel_microphone()
            self._desktop_recording = False
        record = getattr(self.state, "feedback_ledger", {})
        if isinstance(record, dict) and "proactive" in record:
            record["proactive"]["unanswered"] = 0
        self._chat_thinking = True
        self.pet._animate("set_thinking")
        self.pet.begin_reply()

    def _on_thinking_stopped(self) -> None:
        """第一段可见回复结束等待。无正文时由本轮结束信号兜底。"""
        if not self._chat_thinking:
            return
        self._chat_thinking = False
        if not self._xiangqi_thinking:
            self.pet._animate("set_idle")

    #  视觉设置
    def _setting(self, key, default=None):
        """读一个设置项的当前值。"""
        val = self.settings_store.get(key, None)
        if val is None:
            return self.settings._default(key) if key in self.settings._defaults else default
        return val

    def _apply_visual_settings(self) -> None:
        """应用视觉设置（缩放、透明度、行为节拍）。"""
        # scale：实时 resize 桌宠窗（sprite 重缩放帧图 / live2d 重 fit 模型）
        new_scale = float(self._setting("scale", self.pet._scale))
        if abs(new_scale - self.pet._scale) > 0.001:
            self.pet.apply_display_size(new_scale)
        # 透明度：70% - 100% → setWindowOpacity
        op = float(self._setting("opacity", 1.0))
        self.pet.setWindowOpacity(op)
    def _apply_visual_settings_with_rescale(self) -> None:
        """_apply_visual_settings 的增强版：如果缩放变了就重新 prescale 图片。"""
        self._apply_visual_settings()
    def _on_pet_scale_changed(self, new_scale: float) -> None:
        """桌宠缩放变化 → 持久化。

        缩放来源：控制台的缩放设置。
        窗口尺寸调整已由 PetWindow.apply_display_size 完成（先 resize 再 emit，
        所以此处 pet._scale 通常已是新值，不能用「_scale 是否变化」早退）。
        """
        new_scale = round(float(new_scale), 2)
        if abs(self.pet._scale - new_scale) > 0.001:
            self.pet.apply_display_size(new_scale)
        self.settings_store.set("scale", float(new_scale))

    def _on_preview_voice_requested(self, text: str, profile=None) -> bool:
        """试听：用**当前引擎的真实 TTS 实例**播。

        面板之前自己 new 了一个 edge-tts，引擎是 gptsovits/minimax 时，
        听到的压根不是你配的音色。
        """
        if not self.cfg.character.voice_service_enabled:
            return False
        tts = getattr(self, "tts", None)
        if tts is None:
            log.warning("试听失败：语音引擎还没初始化")
            return False
        if hasattr(tts, "preview"):
            return bool(tts.preview(text, profile))
        # speak() 在关闭状态下会直接丢弃 —— 试听时临时打开一下
        was_on = bool(getattr(tts, "enabled", False))
        try:
            if not was_on:
                tts.set_enabled(True)
            tts.speak_as(text, profile) if profile is not None else tts.speak(text)
        except Exception as e:  # noqa: BLE001
            log.warning("试听失败: %s", e)
            return False
        finally:
            if not was_on:
                tts.set_enabled(False)
        return True




    def _on_bot_avatar_changed(self, path: str) -> None:
        """持久化角色头像，并刷新已打开的聊天窗口。"""
        from app.core.qt.qt_compat import QPixmap
        source = Path(path)
        target = (source if source.is_absolute() else Path(self.root) / source).resolve()
        from app.modules.appearance.service import avatar_allowed
        if not avatar_allowed(Path(self.root), target):
            raise ValueError("请选择头像目录中的图片")
        if not target.is_file() or QPixmap(str(target)).isNull():
            raise ValueError("头像文件不存在或无法读取")
        from app.core.configuration.config import save_config_sections
        save_config_sections(Path(self.root) / "config.yaml", {"chat": {"bot_avatar_path": str(target)}})
        self.cfg.chat.bot_avatar_path = str(target)
        if self._chat_window is not None:
            self._chat_window.set_avatar(target, custom=True)
        log.info("桌宠头像已更新：%s", target)

    def _on_developer_mode_changed(self, enabled: bool) -> None:
        """开发者模式开关：记下状态供 dashboard / chat_window 查询。"""
        self.developer_mode = bool(enabled)
        log.info("开发者模式: %s", "开" if enabled else "关")

    def _reset_to_default_settings(self) -> dict:
        """重置所有设置为默认值（写进 settings.json 并立即应用）。"""
        result = self.settings.reset_defaults()
        log.info("已重置默认值")
        return result

    #  帧持久化


    #  聊天窗口
    def _bind_hotkeys(self):
        failed = self.hotkeys.bind([
            (self._setting("quick_hotkey", ""), self._quick_input, None),
            (self._setting("chat_hotkey", ""), self._show_chat_window, None),
            (self._setting("talk_hotkey", ""), self._desktop_press, self._desktop_release),
            (self._setting("silence_hotkey", ""), self._silence, None),
        ])
        if failed:
            self.tray.notify("快捷键未生效", "已被占用或格式有误，仍可使用托盘菜单。" + "、".join(failed))

    def _open_temporary(self):
        from .temporary_chat import TemporaryChat
        if getattr(self, "_temporary", None) is None:
            self._temporary = TemporaryChat(self.cfg.llm)
        self._temporary.show()
        self._temporary.raise_()
        self._temporary.activateWindow()
        self._temporary.entry.setFocus()

    def _stage_composer(self, payload):
        # 拖放只准备草稿。用户检查原草稿、附件和处理范围后再主动发送。
        self._show_chat_window()
        cw = self._chat_window
        if isinstance(payload, Path) and payload.is_file():
            cw._handle_uploaded_files([payload])
        elif isinstance(payload, str) and payload.strip():
            cw.input_edit.insertPlainText(payload)
        cw.input_edit.setFocus()

    def _quick_input(self):
        if getattr(self, "_privacy", False):
            self._show_chat_window()
            return
        self.pet.show()
        self.pet.raise_()
        self.pet.activateWindow()
        self.pet.toggle_chat_input(True)

    def _desktop_press(self):
        cw = self._ensure_chat()
        if cw._mic_busy or cw._generating:
            self.pet.quick_feedback("还在处理上一句，请先停止回复。")
            return
        if not self.cfg.character.voice_service_enabled or not cw.asr_enabled or not cw.asr or getattr(cw, "silent_mode", False):
            self.pet.quick_feedback("语音不可用，请检查声音设置和识别组件。")
            return
        self.pet.show()
        self._desktop_recording = True
        cw._on_mic_pressed()

    def _cancel_hold(self):
        if getattr(self, "_desktop_recording", False):
            self._chat_window.cancel_microphone()
            self._mic_state("idle")

    def _desktop_release(self):
        if getattr(self, "_desktop_recording", False):
            self._desktop_recording = False
            self._chat_window._on_mic_released()

    def _mic_state(self, state):
        if state == "listening":
            self._prepare_desktop_chat()
            self._pause_wake()
            self.pet.begin_reply()
            self.pet.reply_status("在听，松开发送")
        elif state == "recognizing":
            self.pet.reply_status("正在辨认声音…")
        else:
            self._desktop_recording = False
            if state != "sending" and not getattr(self, "_hands_free", False):
                self._resume_wake()
            self.pet.stop_streaming_bubble()
            notes = {"empty": "没听清，再说一次吧。", "busy": "上一句还在回复，语音未发送。",
                     "error": "未能识别，请检查麦克风和本地模型。"}
            if state in notes:
                self.pet.show_bubble(notes[state])

    def _silence(self):
        if self._chat_window is not None:
            self._chat_window.stop_reading()
        elif hasattr(self.tts, "interrupt"):
            self.tts.interrupt()
        self._set_tts_talking(False)

    def _stop_reply(self):
        self._hands_free = False
        self._pause_wake()
        cw = self._chat_window
        if cw is not None and cw._generating:
            cw._on_stop()
            return
        if cw is not None and cw._mic_busy:
            cw.cancel_microphone()
            self._desktop_recording = False
        self.pet.stop_streaming_bubble()
        self._silence()
        self._resume_wake()

    def _show_chat_window(self) -> None:
        cw = self._ensure_chat()
        if cw.isMinimized() is True:
            cw.showNormal()
        else:
            cw.show()
        cw.raise_()
        cw.activateWindow()

    def _ensure_chat(self) -> ChatWindow:
        """同一个会话可在不取得前台焦点的情况下接收桌面消息。"""
        cw = self._chat_window
        if cw is None:
            # 创建 trace recorder（聊天每次会写一条 run 到 SQLite，Dashboard 显示）
            from app.agents.runtime.trace import TraceRecorder
            trace = TraceRecorder(self.root / "data" / "traces.db")
            # 上一个进程留下的 status=running 行只有这里能判死（见 trace.py
            # reclaim_orphan_runs）：不判的话控制台永远显示「进行中」
            try:
                trace.reclaim_orphan_runs()
            except Exception:  # noqa: BLE001
                log.warning("启动回收遗留 running run 失败（不影响聊天）", exc_info=True)
            cw = ChatWindow(
                self.cfg.llm, self.cfg.character,
                asr_enabled=bool(self._setting("voice_input_enabled", self.cfg.asr.enabled)),
                asr_model=self.cfg.asr.model_size,
                asr_language=self.cfg.asr.language,
                registry=self.brain.tool_registry,
                context_provider=self.brain.chat_context,
                trace_recorder=trace,
                langchain_cfg=self.cfg.brain.langchain.model_copy(
                        update={"checkpoint_db": str(self.root / self.cfg.brain.langchain.checkpoint_db)}),
                tts=self.tts,
                memory_store=self.brain.memory,
                chat_cfg=self.cfg.chat,
                # 引擎层上下文对象
                cwd=str(self.root),
                # session_store: brain 上挂的持久化对象（降级时为 None）
                session_store=getattr(self.brain, "session_store", None),
                # skills_dir: brain.skills_dir（非空路径）
                skills_dir=str(getattr(self.brain, "skills_dir", "") or ""),
                # state_provider: 每次拉最新 state，dev mode 改值能反映到新 agent
                state_provider=lambda: self.state_mgr.state,
                runtime_service=self.runtime_service,
                # level_provider: 返回当前桌宠等级,LLM 工具列表按等级过滤
                level_provider=lambda: int(getattr(self.state_mgr.state, "level", 1) or 1),
            )
            cw.reply_ready.connect(self._on_chat_reply_ready)
            cw.streaming_chunk.connect(self._on_streaming_chunk)
            cw.desktop_status.connect(self.pet.reply_status)
            from .companion_modes import MEETING
            cw.silent_mode = getattr(self, "_privacy", False)
            cw.meeting_mode = getattr(self, "_mode", None) == MEETING
            cw.clip_playing.connect(self._clip_playing)
            cw.mic_state.connect(self._mic_state)
            cw.read_voice_replies = bool(self._setting("read_voice_replies", False))
            cw.streaming_done.connect(self._on_streaming_done)
            cw.thinking_started.connect(self._on_thinking_started)
            cw.thinking_stopped.connect(self._on_thinking_stopped)
            self._chat_window = cw
            # 启动扫描：上次运行遗留、**还在跑**的语音合成任务（_voice_pending_jobs
            # 只在内存里，重启就丢）。只捞最近 voice.job_recover_minutes（默认 30）
            # 分钟内还在 pending 的那几个继续盯；done/failed 一律不重播（上一次
            # 会话里已经说过了，重播就是把主人的对话冲掉）。
            try:
                cw._recover_voice_jobs()
            except Exception:  # noqa: BLE001
                log.warning("启动扫描语音合成任务失败（不影响聊天）", exc_info=True)
        return cw

    def _prepare_desktop_chat(self, text=None):
        # 首次打字或开口时并行加载本地依赖，不触发创建会话或网络请求。
        if text is not None and not text.strip():
            return
        from .chat_window import is_placeholder_key, prepare_chat_imports
        if not is_placeholder_key(self.cfg.llm.api_key):
            prepare_chat_imports()

    def _on_quick_chat_sent(self, text: str) -> bool:
        if not text.strip():
            return False
        cw = self._ensure_chat()
        if cw._generating:
            self.pet.quick_feedback("还在回复上一句，输入已保留。")
            return False
        from .chat_window import is_placeholder_key
        if is_placeholder_key(cw.llm_cfg.api_key):
            self.pet.quick_feedback("请先在控制台配置聊天模型。")
            return False
        self.pet.toggle_chat_input(False)
        if self.pet._chat_input is not None:
            self.pet._chat_input.clear()
        cw._quick_send(text)
        return True

    #  控制台
    def _publish_notification(self, title: str, body: str, **kwargs) -> dict | None:
        try:
            store = _attr(self, "notifications")
            if store is not None:
                return store.publish(title, body, **kwargs)
        except Exception:
            log.warning("保存收件箱消息失败", exc_info=True)
        return None

    def _record_alarm_notification(self, text: str, kind: str) -> None:
        item = self._publish_notification(kind, text, category="reminder", target="today")
        self._alarm_notification_id = item["id"] if item else None
        if getattr(self, "_privacy", False):
            self.tray.notify("提醒到点", "请在收件箱查看。")

    def _ack_alarm_notification(self) -> None:
        nid = _attr(self, "_alarm_notification_id")
        if nid:
            try:
                self.notifications.update(nid, "read")
                self.notifications.update(nid, "handle")
            except Exception:
                log.warning("保存提醒处理状态失败", exc_info=True)
            self._alarm_notification_id = None

    def _companion_snapshot(self) -> dict:
        fields = ("strength", "strength_food", "strength_drink", "feeling", "health",
                  "money", "exp", "level", "likability")
        reminders = getattr(self.state_mgr, "reminders", None)
        from app.modules.appearance.service import resolve_avatar, avatar_revision
        custom = getattr(self._chat_window, "_bot_avatar_path", "") or self.cfg.chat.bot_avatar_path
        avatar = resolve_avatar(Path(self.root), custom)
        return {"ok": True, "name": self.cfg.character.name, "pet": {key: getattr(self.state, key, 0) for key in fields},
                "avatar": str(avatar) if avatar else "", "avatar_revision": avatar_revision(avatar),
                "checked_in": self.state.has_checked_in_today(),
                "reminders": [{"id": r.id, "text": r.text, "fire_at": r.fire_at}
                              for r in (reminders.list() if reminders else []) if not r.done]}

    def _open_inbox(self) -> None:
        self._open_dashboard("inbox")

    def _show_settings(self) -> None:
        """打开控制台（设置搬进浏览器控制台了，这里直接开页面）。"""
        self._open_dashboard("settings")

    def _open_dashboard(self, page: str = "") -> None:
        """在浏览器打开开发者控制台（设置都在里面）。"""
        app = self._find_app()
        if app is not None and hasattr(app, "open_dashboard"):
            try:
                app.open_dashboard(page=page) if isinstance(page, str) and page else app.open_dashboard()
                return
            except Exception:  # noqa: BLE001
                log.debug("app.open_dashboard 失败", exc_info=True)
        from app.main import (start_dashboard_subprocess, wait_dashboard_ready,
                               TRACE_PORT)
        from pathlib import Path as _P
        pid = start_dashboard_subprocess(_P(self.root), port=TRACE_PORT)
        if pid is not None and wait_dashboard_ready(port=TRACE_PORT, timeout=8.0):
            from app.main import open_dashboard_in_browser
            open_dashboard_in_browser(TRACE_PORT, page if isinstance(page, str) else "")

    def _wait_port_async(self, port: int, timeout: float, slot) -> None:
        """在 worker 线程里等端口就绪。

        原来是在 GUI 线程上 socket 轮询 + time.sleep(0.2)，
        桌宠会整个冻住 6~8 秒。现在丢到 worker 线程，
        结果通过信号回到主线程再处理（slot 必须是本对象的方法，
        这样才是 queued 连接，回主线程执行）。
        """
        from app.core.qt.qt_compat import QThread

        class _PortWaiter(QThread):
            ready = Signal(bool)

            def __init__(self, p, t):
                super().__init__()
                self._port = p
                self._timeout = t

            def run(self):
                import socket
                import time
                deadline = time.time() + self._timeout
                while time.time() < deadline:
                    try:
                        with socket.create_connection(("127.0.0.1", self._port),
                                                     timeout=0.5):
                            self.ready.emit(True)
                            return
                    except OSError:
                        time.sleep(0.2)
                self.ready.emit(False)

        w = _PortWaiter(port, timeout)
        w.ready.connect(slot)
        self._port_waiter = w   # 保留引用防 GC
        w.start()

    def _open_demo(self) -> None:
        """打开纯静态 Live2D Demo（本地 8765）：优先用 App 入口，否则直接启子进程。"""
        app = self._find_app()
        if app is not None and hasattr(app, "open_demo"):
            app.open_demo()
            return
        from app.main import (start_demo_subprocess, DEMO_PORT)
        from pathlib import Path
        root = Path.cwd()
        if start_demo_subprocess(root, port=DEMO_PORT) is None:
            self.pet.show_bubble("Live2D Demo 启动失败", duration_ms=3000)
            return
        self._wait_port_async(DEMO_PORT, 6.0, self._on_demo_ready)

    def _on_demo_ready(self, ok: bool) -> None:
        """Live2D Demo 端口探测结束（主线程）。"""
        if ok:
            from app.main import open_in_browser, DEMO_PORT
            open_in_browser(f"http://127.0.0.1:{DEMO_PORT}/")
        else:
            self.pet.show_bubble("Live2D Demo 启动超时", duration_ms=3000)

    def _open_trace(self) -> None:
        """打开 FastAPI Agent Trace 可视化面板（开发者，8766）。"""
        app = self._find_app()
        if app is not None and hasattr(app, "open_dashboard"):
            app.open_dashboard()
            return
        from app.main import (start_dashboard_subprocess, TRACE_PORT)
        from pathlib import Path
        root = Path.cwd()
        if start_dashboard_subprocess(root, port=TRACE_PORT) is None:
            self.pet.show_bubble("Agent Trace 启动失败", duration_ms=3000)
            return
        self._wait_port_async(TRACE_PORT, 8.0, self._on_trace_ready)

    def _on_trace_ready(self, ok: bool) -> None:
        """Agent Trace 端口探测结束（主线程）。"""
        if ok:
            from app.main import open_in_browser, TRACE_PORT
            open_in_browser(f"http://127.0.0.1:{TRACE_PORT}")
        else:
            self.pet.show_bubble("Agent Trace 启动超时", duration_ms=3000)

    def _find_app(self):
        """找到 App 实例（通过 Qt 顶层窗口反查不靠谱，用 App 注入更稳）。"""
        # App 把自己挂到了 QApplication 的静态属性上（启动时设置）
        from app.core.qt.qt_compat import QApplication
        qa = QApplication.instance()
        return getattr(qa, "_desktop_pet_app", None) if qa else None

    def _show_memory_popup(self) -> None:
        """打开长期记忆管理面板（复用聊天窗的「记忆」面板）。"""
        self._show_chat_window()
        cw = self._chat_window
        if cw is not None:
            cw._open_memory()

    #  模型配置
    def _on_model_config_changed(self, cfg: dict) -> None:
        """用户修改了模型配置，更新 cfg.llm 并重建模型适配器。"""
        self.cfg.llm.base_url = cfg["base_url"]
        self.cfg.llm.api_key = cfg["api_key"]
        self.cfg.llm.model = cfg["model"]
        self.cfg.llm.temperature = cfg["temperature"]
        self.cfg.llm.max_tokens = cfg["max_tokens"]
        self.cfg.llm.timeout = cfg["timeout"]
        self.cfg.llm.stream = cfg["stream"]
        log.info("模型配置已更新：%s @ %s", cfg["model"], cfg["base_url"])
        # 通知 brain 重建 proactive 的模型适配器
        if self.brain.proactive is not None:
            self.brain.proactive.update_llm_config(self.cfg.llm)
            # 面板的「超时时间」也要管主动关心 —— 之前它固定走
            # chat.request_timeout_s（默认 20 秒），面板写 60 实际还是 20
            setter = getattr(self.brain.proactive, "set_request_timeout", None)
            if callable(setter):
                setter(int(self.cfg.llm.timeout))

    def _on_voice_changed(self, voice: str) -> None:
        """用户修改了 TTS 语音，更新 TTS 引擎。"""
        if voice:
            self.cfg.character.tts_voice = voice
            self.tts.voice = voice
            log.info("TTS 语音已更新：%s", voice)
        else:
            self.cfg.character.tts_enabled = False
            self.tts.set_enabled(False)
            log.info("TTS 已关闭")

    #  Live2D 专属（控制台「Live2D 外观」区）
    def _live2d_renderer(self):
        """当前是不是 Live2D 渲染器（sprite 没有分类外观）。"""
        r = getattr(self.pet, "renderer", None)
        if r is None or not hasattr(r, "activate_menu_item"):
            return None
        try:
            if r.get_renderer_type() != "live2d":
                return None
        except Exception:  # noqa: BLE001
            return None
        return r

    def _on_live2d_item_activated(self, group_id: str, item_id: str) -> None:
        """Live2D：应用一个分类条目（特殊/发型/配件/手势/表情）。"""
        r = self._live2d_renderer()
        if r is not None:
            r.activate_menu_item(group_id, item_id)
            choices = self.settings_store.get("live2d_appearance", {})
            choices = dict(choices) if isinstance(choices, dict) else {}
            choices[str(Path(r.model_dir).resolve())] = r.export_appearance()
            self.settings_store.set("live2d_appearance", choices)
            log.info("Live2D 外观已切换：%s", item_id)

    def _on_appearance_ready(self):
        """首帧和换模型时恢复当前模式，避免把存档里的好心情误当作刚刚升级。"""
        self._restore_live2d_appearance()
        self._in_idle_lonely = self._in_late_night = False
        if self._mode == REST:
            self.pet._animate("set_sleep")
        snapshot = self.state_mgr.latest_snapshot()
        self._care_scene = "cheerful" if snapshot.mood_band == "HIGH" else ""
        self._on_state_expression(snapshot)

    def _restore_live2d_appearance(self) -> None:
        renderer = self._live2d_renderer()
        if renderer is not None:
            choices = self.settings_store.get("live2d_appearance", {})
            if isinstance(choices, dict):
                renderer.restore_appearance(choices.get(str(Path(renderer.model_dir).resolve()), {}))

    def _on_live2d_reset(self) -> None:
        """Live2D：复位全部外观。"""
        r = self._live2d_renderer()
        if r is not None:
            r.reset_all_appearance()
            choices = self.settings_store.get("live2d_appearance", {})
            choices = dict(choices) if isinstance(choices, dict) else {}
            choices[str(Path(r.model_dir).resolve())] = r.export_appearance()
            self.settings_store.set("live2d_appearance", choices)
            log.info("Live2D 外观已全部复位")

    def _on_random_exp_changed(self, enabled: bool) -> None:
        """Live2D：挂机随机表情开关。"""
        r = self._live2d_renderer()
        if r is not None:
            r.set_random_expressions(bool(enabled))
            self.settings_store.set("random_exp_enabled", bool(enabled))
            log.info("挂机随机表情：%s", "开" if enabled else "关")

    def _on_random_interval_changed(self, lo: int, hi: int) -> None:
        """Live2D：挂机随机间隔。"""
        r = self._live2d_renderer()
        if r is not None and hasattr(r, "set_random_interval"):
            r.set_random_interval(int(lo), int(hi))
            store = self.settings_store
            store.set("random_min_s", int(lo))
            store.set("random_max_s", int(hi))

    def _on_max_fps_changed(self, fps: int) -> None:
        """Live2D：渲染帧率上限。"""
        r = self._live2d_renderer()
        if r is not None and hasattr(r, "set_max_fps"):
            r.set_max_fps(int(fps))
            self.settings_store.set("max_fps", int(fps))

    def _on_live2d_idle_fps_changed(self, fps: int) -> None:
        """Live2D：静置（无人看）帧率上限。

        交互时还是 max_fps；这个只影响“没人看它的那段时间”。
        透明窗叠合每帧都要重做，帧率是开销的主要来源。
        """
        r = self._live2d_renderer()
        if r is not None and hasattr(r, "set_idle_fps"):
            r.set_idle_fps(int(fps))
            self.settings_store.set("live2d_idle_fps", int(fps))

    def _on_tts_config_changed(self, cfgd: dict, *, persist: bool = True) -> None:
        """TTS 引擎与参数：持久化 + 后台线程重建引擎（热切换）。"""
        store = self.settings_store
        keymap = {"voice_service_enabled": "voice_service_enabled", "tts_enabled": "tts_enabled", "engine": "tts_engine",
                  "minimax_voice_id": "minimax_voice_id",
                  "gptsovits_url": "gptsovits_url",
                  "ref_audio": "gptsovits_ref_audio",
                  "prompt_text": "gptsovits_prompt_text",
                  "current_voice": "current_voice"}
        from app.core.configuration.pet_settings import VOICE_API_KEYS
        keymap.update({key: key for key in VOICE_API_KEYS})
        if persist:
            store.set_many({skey: cfgd[k] for k, skey in keymap.items() if k in cfgd})
        c = self.cfg.character
        c.voice_service_enabled = bool(cfgd.get("voice_service_enabled", c.voice_service_enabled))
        if getattr(self, "_chat_window", None) is not None:
            self._chat_window.set_voice_service_enabled(c.voice_service_enabled)
        if not c.voice_service_enabled and self.tts is not None:
            self.tts.set_service_enabled(False)
        c.tts_enabled = bool(cfgd.get("tts_enabled", c.tts_enabled))
        c.tts_engine = str(cfgd.get("engine", c.tts_engine))
        c.minimax_voice_id = str(cfgd.get("minimax_voice_id", c.minimax_voice_id))
        for key in VOICE_API_KEYS:
            if key in cfgd:
                setattr(c, key, str(cfgd[key]))
        c.gptsovits_url = str(cfgd.get("gptsovits_url", getattr(c, "gptsovits_url", "")))
        c.gptsovits_ref_audio = str(cfgd.get("ref_audio", getattr(c, "gptsovits_ref_audio", "")))
        c.gptsovits_prompt_text = str(cfgd.get("prompt_text", getattr(c, "gptsovits_prompt_text", "")))
        if "current_voice" in cfgd:
            c.current_voice = str(cfgd["current_voice"] or "")
        import threading
        # 重建是异步的：先把状态置为「正在切换」，面板保存后回读它，
        # 失败时能看到「保存成功但重建失败：<原因>」，而不是只看到 ok。
        self._tts_rebuild = {"state": "rebuilding", "error": "",
                             "updated": time.time()}
        self._tts_revision = getattr(self, "_tts_revision", 0) + 1
        threading.Thread(target=self._rebuild_tts_blocking, kwargs={"revision": self._tts_revision}, daemon=True,
                         name="tts-rebuild").start()
        log.info("语音引擎配置已保存，正在切换…")

    def _settings_payload(self) -> dict:
        """设置值 + TTS 重建状态（控制台据此区分「保存成功 / 重建失败」）。"""
        values = self.settings.values()
        values["_tts_rebuild"] = getattr(
            self, "_tts_rebuild",
            {"state": "idle", "error": "", "updated": 0})
        return values

    def _settings_secret(self, key: str) -> str:
        """某个密钥项的原值（控制台点「小眼睛」时才问）。

        只给 secret 类设置项的原值；别的一律空字符串 —— 别把别的东西
        顺着这个口子漏出去。密钥不进日志。
        """
        try:
            return self.settings.secret_value(str(key or ""))
        except Exception:  # noqa: BLE001 - 读不到就说读不到
            log.warning("读取密钥 %s 失败", key)
            return ""

    def _rebuild_tts_blocking(self, revision=None) -> None:
        """按 cfg 重建 TTS 引擎（后台线程；minimax 首次克隆可能耗时）。"""
        try:
            from app.main import _build_tts
            from pathlib import Path as _P
            root = _P(self.root)
            new_tts = _build_tts(self.cfg, root)
            if revision is not None and revision != self._tts_revision:
                new_tts.set_service_enabled(False)
                return
            if not self.cfg.character.voice_service_enabled:
                self.tts = new_tts
                if getattr(self, "_chat_window", None) is not None:
                    self._chat_window.tts = new_tts
                self._tts_rebuild = {"state": "ok", "error": "", "updated": time.time()}
                return
            # GPT-SoVITS 的构造函数只存 url、不联网，地址填错也「建成」了。
            # 这里补一次轻量连通性探测（3 秒），连不上就明确失败，
            # 别让面板显示「已生效」而下次说话才报错。
            engine = str(getattr(self.cfg.character, "tts_engine", "") or "")
            if engine == "gptsovits":
                url = str(getattr(self.cfg.character, "gptsovits_url", "") or "")
                if url:
                    import httpx
                    try:
                        httpx.get(url, timeout=3.0, follow_redirects=True)
                    except Exception as e:  # noqa: BLE001
                        raise RuntimeError(
                            "GPT-SoVITS 服务 %s 连不上（%s）——请确认 api_v2 已启动"
                            % (url, str(e) or type(e).__name__)) from e
            old_tts = self.tts
            if old_tts is not None:
                old_tts.set_service_enabled(False)
            new_tts.silent_mode = getattr(self, "_privacy", False)
            self.tts = new_tts
            if getattr(self, "_chat_window", None) is not None:
                # 聊天窗已打开时也必须替换实例，不能继续持有被停用的旧引擎。
                self._chat_window.tts = new_tts
            self._setup_lipsync()   # 重新挂口型同步钩子
            self._tts_rebuild = {"state": "ok", "error": "",
                                 "updated": time.time()}
            log.info("TTS 引擎已热切换：%s", type(new_tts).__name__)
        except Exception as e:  # noqa: BLE001
            if revision is not None and revision != self._tts_revision:
                return
            self._tts_rebuild = {"state": "failed",
                                 "error": (str(e) or type(e).__name__)[:300],
                                 "updated": time.time()}
            log.exception("TTS 引擎重建失败，保留原引擎")

    def _on_proactive_changed(self, cfgd: dict) -> None:
        """主动关心开关与间隔。"""
        store = self.settings_store
        store.set("proactive_enabled", bool(cfgd.get("enabled", True)))
        store.set("proactive_min_minutes", int(cfgd.get("min_minutes", 25)))
        store.set("proactive_max_minutes", int(cfgd.get("max_minutes", 45)))
        p = getattr(self.brain, "proactive", None)
        if p is not None:
            if hasattr(p, "apply_interval"):
                p.apply_interval(int(cfgd.get("min_minutes", 25)),
                                 int(cfgd.get("max_minutes", 45)))
            else:
                p.min_minutes = max(1, int(cfgd.get("min_minutes", 25)))
                p.max_minutes = max(p.min_minutes + 1, int(cfgd.get("max_minutes", 45)))
                if hasattr(p, "_reschedule_decide_timer"):
                    try:
                        p._reschedule_decide_timer()
                    except Exception:  # noqa: BLE001
                        pass
            enabled = bool(cfgd.get("enabled", True))
            if enabled and hasattr(p, "start"):
                p.start()
            elif not enabled and hasattr(p, "stop"):
                p.stop()
        else:
            log.info("主动关心将在重启后生效（当前未启用）")
        log.info("主动关心：%s", cfgd)

    def _on_aw_config_changed(self, cfgd: dict) -> None:
        """活动感知：主人改了 enabled / server URL / 回看 / 数量, 立刻
        同步给 ProactiveBrain.apply_aw_config (下次 _fire 就生效)。也持久化
        到 settings_store + config.yaml (跟 chat_overrides 一样, 不重写全 yaml)。
        """
        enabled = bool(cfgd.get("enabled", False))
        server_url = str(cfgd.get("server_url", "http://127.0.0.1:5600"))
        lookback = max(1, int(cfgd.get("proactive_lookback_minutes", 30) or 30))
        max_events = max(1, int(cfgd.get("proactive_max_events", 15) or 15))

        # 持久化: settings_store + config.yaml
        try:
            store = self.settings_store
            store.set("activitywatch_enabled", enabled)
            store.set("activitywatch_server_url", server_url)
            store.set("activitywatch_lookback", lookback)
            store.set("activitywatch_max_events", max_events)
            # 同步到 cfg (内存) — 不落 yaml, 避免每次热改就改配置文件
            if hasattr(self, "cfg") and self.cfg is not None:
                self.cfg.activitywatch.enabled = enabled
                self.cfg.activitywatch.server_url = server_url
                self.cfg.activitywatch.proactive_lookback_minutes = lookback
                self.cfg.activitywatch.proactive_max_events = max_events
        except Exception:
            log.exception("persist aw config")

        # 推给 ProactiveBrain
        p = getattr(self.brain, "proactive", None)
        if p is None:
            log.info("主动关心未启用, AW 配置已存, 重启后生效")
            return
        # 构造一个轻量 cfg-like 对象给 proactive (避免新增模型类)
        from types import SimpleNamespace
        aw_cfg = SimpleNamespace(
            enabled=enabled,
            server_url=server_url,
            proactive_lookback_minutes=lookback,
            proactive_max_events=max_events,
        )
        if hasattr(p, "apply_aw_config"):
            p.apply_aw_config(aw_cfg)
        else:
            p._aw_cfg = aw_cfg
        log.info("aw cfg 更新: %s", cfgd)

    def _on_renderer_changed(self, renderer: str) -> None:
        """渲染器切换（持久化，重启生效）。"""
        self.settings_store.set("renderer", str(renderer))
        log.info("渲染器已设为 %s，重启桌宠后生效", renderer)

    def _on_hide_watermark_changed(self, on: bool) -> None:
        """隐藏水印开关（持久化，重启生效）。"""
        self.settings_store.set("hide_watermark", bool(on))
        log.info("水印设置已保存，重启桌宠后生效")

    # _on_character_changed 已删 — 人设改读 characters/<file>.yaml,
    # 不在设置面板运行时改。重启用 load_config 读最新 yaml。

    def _on_always_on_top_changed(self, enabled: bool) -> None:
        """窗口置顶开关（立即生效并持久化）。"""
        fn = getattr(self.pet, "set_always_on_top", None)
        if callable(fn):
            fn(bool(enabled))
        self.settings_store.set("always_on_top", bool(enabled))
        log.info("窗口置顶：%s", "开" if enabled else "关")

    def _on_save_settings(self) -> None:
        """把运行中的实际值回写 settings.json（渲染器 / 贴纸这类由运行时决定）。"""
        store = self.settings_store
        try:
            r = self._live2d_renderer()
            if r is not None:
                store.set("random_exp_enabled",
                          bool(r.is_random_expressions_enabled()))
                if hasattr(r, "profile"):
                    store.set("random_min_s", int(r.profile.random_min_s))
                    store.set("random_max_s", int(r.profile.random_max_s))
                store.set("max_fps", int(getattr(r, "max_fps", 30)))
            log.info("设置已手动保存")
        except Exception:  # noqa: BLE001
            log.exception("保存设置失败")

    def _apply_stored_window_settings(self) -> None:
        """启动时应用 settings.json 里保存的窗口类设置（保存按钮/自动保存写入）。"""
        store = self.settings_store
        try:
            aot = store.get("always_on_top", None)
            if aot is not None:
                fn = getattr(self.pet, "set_always_on_top", None)
                if callable(fn):
                    fn(bool(aot))
            scale = store.get("scale", None)
            if scale is not None:
                self.pet.apply_display_size(float(scale))
            opacity = store.get("opacity", None)
            if opacity is not None:
                self.pet.setWindowOpacity(float(opacity))
            r = self._live2d_renderer()
            if r is not None:
                re_en = store.get("random_exp_enabled", None)
                if re_en is not None:
                    r.set_random_expressions(bool(re_en))

            r = self._live2d_renderer()
            if r is not None:
                rmin = store.get("random_min_s", None)
                rmax = store.get("random_max_s", None)
                if rmin is not None and rmax is not None \
                        and hasattr(r, "set_random_interval"):
                    r.set_random_interval(int(rmin), int(rmax))
                mf = store.get("max_fps", None)
                if mf is not None and hasattr(r, "set_max_fps"):
                    r.set_max_fps(int(mf))
                # Live2D 静置帧率（启动时就应用，不要等到保存）
                idf = store.get("live2d_idle_fps", None)
                if idf is not None and hasattr(r, "set_idle_fps"):
                    r.set_idle_fps(int(idf))
            # 主动关心（间隔与开关）
            pe = store.get("proactive_enabled", None)
            if pe is not None and getattr(self.brain, "proactive", None) is not None:
                if hasattr(self.brain.proactive, "apply_interval"):
                    self.brain.proactive.apply_interval(
                        int(store.get("proactive_min_minutes", 25)),
                        int(store.get("proactive_max_minutes", 45)))
                if not bool(pe) and hasattr(self.brain.proactive, "stop"):
                    self.brain.proactive.stop()
            # 行为节拍（idle / walk / decide）—— 之前运行时改了有效，
            # 重启就丢（store 里有值但启动时没人读）
            # 角色名 / 人设 不再从 settings.json 读, 改从 characters/<file>.yaml
            # load_config 启动时已读 yaml 覆盖 cfg.character, 不需要这里再补。
        except Exception:  # noqa: BLE001
            log.exception("启动应用已保存设置失败")

    def _init_model_config_ui(self) -> None:
        """启动时把 cfg.llm 的值灌进设置中枢（控制台读的是这份）。"""
        self.settings_store.set_many({
            "model_base_url": self.cfg.llm.base_url,
            "model_api_key": self.cfg.llm.api_key,
            "model_name": self.cfg.llm.model,
            "model_temperature": self.cfg.llm.temperature,
            "model_max_tokens": self.cfg.llm.max_tokens,
            "model_timeout": self.cfg.llm.timeout,
            "model_stream": self.cfg.llm.stream,
        })

    #  控制服务：把控制台改的设置应用到运行中的桌宠
    def _apply_settings_changed(self, changes: dict) -> None:
        """一批设置改完了 → 立即应用到桌宠。

        设置中枢已经落盘了，这里只管「让桌宠真的变」。
        """
        changes = changes or {}
        if not changes:
            return

        if "desktop_mode" in changes:
            self._choose_mode(changes["desktop_mode"], save=False)
        if "voice_input_enabled" in changes and self._chat_window is not None:
            cw = self._chat_window
            cw.asr_enabled = bool(changes["voice_input_enabled"])
            cw.set_voice_service_enabled(self.cfg.character.voice_service_enabled)
            if not cw.asr_enabled:
                self._mic_state("idle")
        if "read_voice_replies" in changes and self._chat_window is not None:
            self._chat_window.read_voice_replies = bool(changes["read_voice_replies"])
        if any(key.endswith("_hotkey") for key in changes):
            self._bind_hotkeys()
        if "ui_theme" in changes:
            from app.ui.theme_manager import install_theme
            self.theme_manager = install_theme(changes["ui_theme"])

        # -- 视觉 --------------------------------------------------------
        if "scale" in changes:
            self._on_pet_scale_changed(float(changes["scale"]))
        if "opacity" in changes:
            self.pet.setWindowOpacity(float(changes["opacity"]))
        if "always_on_top" in changes:
            self._on_always_on_top_changed(bool(changes["always_on_top"]))
        if "max_fps" in changes:
            self._on_max_fps_changed(int(changes["max_fps"]))
        if "live2d_idle_fps" in changes:
            self._on_live2d_idle_fps_changed(int(changes["live2d_idle_fps"]))

        # -- 行为 --------------------------------------------------------
        if any(k in changes for k in ("proactive_enabled",
                                      "proactive_min_minutes",
                                      "proactive_max_minutes")):
            self._on_proactive_changed({
                "enabled": bool(self._setting("proactive_enabled", True)),
                "min_minutes": int(self._setting("proactive_min_minutes", 25)),
                "max_minutes": int(self._setting("proactive_max_minutes", 45)),
            })
        if any(k.startswith("activitywatch_") for k in changes):
            self._on_aw_config_changed({
                "enabled": bool(self._setting("activitywatch_enabled", False)),
                "server_url": str(self._setting(
                    "activitywatch_server_url", "http://127.0.0.1:5600")),
                "proactive_lookback_minutes": int(
                    self._setting("activitywatch_lookback", 30)),
                "proactive_max_events": int(
                    self._setting("activitywatch_max_events", 15)),
            })
        if "developer_mode" in changes:
            self._on_developer_mode_changed(bool(changes["developer_mode"]))

        # -- Live2D ------------------------------------------------------
        if "random_exp_enabled" in changes:
            self._on_random_exp_changed(bool(changes["random_exp_enabled"]))
        if "random_min_s" in changes or "random_max_s" in changes:
            self._on_random_interval_changed(
                int(self._setting("random_min_s", 20)),
                int(self._setting("random_max_s", 50)))

        # -- 语音 --------------------------------------------------------
        # 先更新音色再启动后台重建，避免新引擎读到上一份音色。
        if "tts_voice" in changes:
            self._on_voice_changed(str(changes["tts_voice"]))
        if any(k.startswith(("tts_", "xiaomi_", "minimax_", "openai_tts_")) or k in ("voice_service_enabled", "current_voice", "minimax_voice_id",
                                            "gptsovits_url",
                                            "gptsovits_ref_audio",
                                            "gptsovits_prompt_text")
               for k in changes):
            character = self.cfg.character
            from app.core.configuration.pet_settings import VOICE_API_KEYS
            self._on_tts_config_changed({
                **{key: str(self._setting(key, getattr(character, key))) for key in VOICE_API_KEYS},
                "voice_service_enabled": bool(self._setting("voice_service_enabled", character.voice_service_enabled)),
                "tts_enabled": bool(self._setting("tts_enabled", character.tts_enabled)),
                "engine": str(self._setting("tts_engine", character.tts_engine)),
                "minimax_voice_id": str(self._setting("minimax_voice_id", character.minimax_voice_id)),
                "gptsovits_url": str(self._setting(
                    "gptsovits_url", character.gptsovits_url)),
                "ref_audio": str(self._setting("gptsovits_ref_audio", character.gptsovits_ref_audio)),
                "prompt_text": str(self._setting("gptsovits_prompt_text", character.gptsovits_prompt_text)),
                "current_voice": str(self._setting("current_voice", character.current_voice)),
            }, persist=False)
        if (hasattr(self, "tray") and changes.keys() &
                {"voice_service_enabled", "voice_input_enabled", "wake_word_enabled", "wake_words"}):
            self._configure_wake()
        # -- 模型 --------------------------------------------------------
        if any(k.startswith("model_") for k in changes):
            # 只应用本次变更；旧 settings.json 可能保留手工修改 config.yaml
            # 之前的值，切流式开关不能把模型地址或密钥一并改回旧值。
            llm = self.cfg.llm
            self._on_model_config_changed({
                "base_url": str(changes.get("model_base_url", llm.base_url)),
                "api_key": str(changes.get("model_api_key", llm.api_key)),
                "model": str(changes.get("model_name", llm.model)),
                "temperature": float(changes.get("model_temperature", llm.temperature)),
                "max_tokens": int(changes.get("model_max_tokens", llm.max_tokens)),
                "timeout": int(changes.get("model_timeout", llm.timeout)),
                "stream": bool(changes.get("model_stream", llm.stream)),
            })

        # -- 渲染器 / 水印（重启生效，只落盘） -----------------------------
        if "renderer" in changes:
            self.settings_store.set("renderer", str(changes["renderer"]))
        if "hide_watermark" in changes:
            self.settings_store.set("hide_watermark", bool(changes["hide_watermark"]))

    #  控制服务：运行时动作
    def _control_action(self, action: str, params: dict) -> dict:
        """控制台点的那些「一次性动作」。"""
        action = str(action or "")
        params = params or {}
        if action == "mobile":
            from app.modules.mobile.desktop import DesktopBridge
            from app.modules.mobile.gateway import Gateway
            if not getattr(self, "_mobile", None):
                self._mobile = Gateway(self.root / "data", self.runtime_service, DesktopBridge(self))
            try:
                return self._mobile.manage(params)
            except (ValueError, OSError, ImportError) as exc:
                return {"ok": False, "error": str(exc)}
        if action == "companion_snapshot":
            return self._companion_snapshot()
        if action == "open_chat":
            self._show_chat_window()
            return {"ok": True, "message": "聊天窗口已打开"}
        if action == "reminder_delete":
            rid = str(params.get("reminder_id") or "")
            if not rid:
                return {"ok": False, "error": "提醒编号为空"}
            reminders = self.state_mgr.reminders
            if not reminders.remove(rid):
                if not reminders.last_save_ok and any(r.id == rid for r in reminders.list()):
                    return {"ok": False, "error": "提醒保存失败，本次取消未生效，请稍后重试"}
                return {"ok": False, "error": "提醒已触发或不存在，请刷新列表"}
            if not reminders.last_save_ok:
                return {"ok": False, "error": "提醒未能保存，请稍后重试"}
            from app.core.platform import win_alarm
            win_alarm.disarm_key(rid)
            return {"ok": True, "message": "提醒已取消"}
        if action == "checkin":
            checked = self.state.has_checked_in_today()
            self._on_checkin()
            return {"ok": True, "message": "今天已经签到过啦" if checked else "签到成功，金币 +100"}
        if action == "open_pet_panel":
            from app.core.qt.qt_compat import QCursor
            self.pet._show_pet_panel(QCursor.pos(), tab=0)
            return {"ok": True, "message": "桌宠面板已打开"}
        if action == "voice_job_retry" and not self.cfg.character.voice_service_enabled:
            return {"ok": False, "error": "语音服务已关闭，请先在声音页启用"}
        if action == "voice_job_retry":
            tool = params.get("tool")
            args = params.get("args")
            job_id = str(params.get("job_id") or "")
            if tool not in {"mcp_voice_speak", "mcp_voice_sing"} or not isinstance(args, dict):
                return {"ok": False, "error": "任务不支持重试"}
            self._show_chat_window()
            cw = self._chat_window
            if job_id in getattr(cw, "_voice_retry_busy", set()):
                return {"ok": False, "error": "此任务正在重试，请稍候"}
            if cw.registry is None or tool not in cw.registry.names():
                return {"ok": False, "error": "语音工具未连接"}
            from app.ui.chat_window.utils import read_voice_job
            if read_voice_job(job_id).get("state") not in {"failed", "cancelled"}:
                return {"ok": False, "error": "任务当前不能重试"}
            if not hasattr(cw, "_voice_retry_entries"):
                cw._voice_retry_entries = {}
            cw._voice_retry_entries[job_id] = (tool, json.dumps(args, ensure_ascii=False))
            cw._voice_job_action("retry", job_id)
            return {"ok": True, "message": "已提交重新合成请求"}
        if action == "reminder_snooze":
            text = str(params.get("text") or "").strip()[:16000]
            if not text:
                return {"ok": False, "error": "提醒内容为空"}
            reminders = self.state_mgr.reminders
            reminders.add(300, text)
            if reminders.last_save_ok and params.get("notification_id") and params.get("notification_id") == _attr(self, "_alarm_notification_id"):
                self.alarm.dismiss()
                self._alarm_notification_id = None
            return {"ok": True} if reminders.last_save_ok else {"ok": False, "error": "提醒未能保存"}
        if action == "dismiss_alarm":
            if params.get("notification_id") and params.get("notification_id") == _attr(self, "_alarm_notification_id"):
                self.alarm.dismiss()
                self._alarm_notification_id = None
            return {"ok": True}
        if action == "live2d_activate":
            group_id = str(params.get("group_id") or "")
            item_id = str(params.get("item_id") or "")
            r = self._live2d_renderer()
            if r is None:
                return {"ok": False, "error": "当前不是 Live2D 渲染器"}
            r.activate_menu_item(group_id, item_id)
            return {"ok": True, "active": sorted(r.get_active_items())}
        if action == "live2d_reset":
            r = self._live2d_renderer()
            if r is None:
                return {"ok": False, "error": "当前不是 Live2D 渲染器"}
            r.reset_all_appearance()
            return {"ok": True, "active": []}
        if action == "preview_voice" and not self.cfg.character.voice_service_enabled:
            return {"ok": False, "error": "语音服务已关闭，请先在声音页启用"}
        if action == "preview_voice":
            text = str(params.get("text") or "").strip()
            if not text:
                name = getattr(self.cfg.character, "name", "") or "桌宠"
                text = f"你好呀，我是{name}，很高兴见到你。"
            profile_name = str(params.get("voice") or "")
            profile = self._voice_profile_by_name(profile_name) if profile_name else None
            if profile_name and profile is None:
                return {"ok": False, "error": "音色不存在，请重新读取"}
            accepted = self._on_preview_voice_requested(text[:200], profile)
            return {"ok": accepted, "message": "试听已加入朗读队列" if accepted else "",
                    "error": "" if accepted else "语音引擎暂不可用"}
        if action == "voice_profiles":
            from app.core.configuration.config import add_local_voice_profiles
            add_local_voice_profiles(self.cfg.character, Path(self.root))
            profiles = [{"name": v.name, "engine": "gptsovits" if v.ref_audio else "edge",
                         "ref_audio": v.ref_audio, "prompt_text": v.prompt_text}
                        for v in (getattr(self.cfg.character, "voices", []) or [])]
            return {"ok": True, "items": profiles}
        if action == "set_avatar":
            path = str(params.get("path") or "")
            if not path:
                return {"ok": False, "error": "没给头像路径"}
            try:
                self._on_bot_avatar_changed(path)
            except (OSError, ValueError) as exc:
                return {"ok": False, "error": str(exc)}
            return {"ok": True, "path": self.cfg.chat.bot_avatar_path}
        if action == "reset_defaults":
            return self._reset_to_default_settings()
        if action == "dev_state":
            snapshot = params.get("snapshot")
            if not isinstance(snapshot, dict):
                return {"ok": False, "error": "没给状态快照"}
            if params.get("confirm") != "edit-state":
                return {"ok": False, "error": "状态修改需要确认影响游玩体验"}
            from contextlib import nullcontext
            from app.modules.pet.debug_state import edited_state, state_editor
            from app.core.persistence.recovery import backup_file
            runtime = getattr(self, "runtime_service", None)
            try:
                with runtime.maintenance_window() if runtime else nullcontext():
                    drain = getattr(self.state_mgr, "_drain_feedback", None)
                    if drain:
                        drain()
                    candidate = edited_state(self.state, snapshot)
                    keys = (*snapshot, "exp", "level", "mode")
                    if all(getattr(self.state, key) == getattr(candidate, key) for key in keys):
                        return state_editor(self.state)
                    store = self.state_mgr.save_store
                    backup_file(store.path)
                    store.write_sync(candidate)
                    old_mode = self.state.mode
                    for key in keys:
                        setattr(self.state, key, getattr(candidate, key))
                    self.state._bands = candidate._bands
                    self.state._fire_change()
                    if old_mode != self.state.mode and self.state.on_mode_change:
                        self.state.on_mode_change(old_mode, self.state.mode)
                    self._on_tool_level_changed()
                    log.info("维护模式修改桌宠状态字段：%s", ", ".join(sorted(snapshot)))
                    return state_editor(self.state)
            except (ValueError, OSError) as exc:
                return {"ok": False, "error": "状态未修改：" + str(exc)}
        if action == "dev_state_read":
            from app.modules.pet.debug_state import state_editor
            return state_editor(self.state)
        # -- Live2D：模型 / 场景 / 动作配置 -------------------------------
        if action == "live2d_models":
            return {"ok": True, "models": self._live2d_models()}
        if action == "live2d_switch_model":
            return self._live2d_switch_model(str(params.get("path") or ""))
        if action == "live2d_scene_save":
            return self._live2d_scene_save(
                str(params.get("scene_id") or ""), params.get("bundle"))
        if action == "live2d_scene_reset":
            return self._live2d_scene_reset(str(params.get("scene_id") or ""))
        if action == "live2d_action_save":
            return self._live2d_action_save(params)
        if action == "live2d_action_delete":
            return self._live2d_action_delete(str(params.get("id") or ""))
        if action == "live2d_action_play":
            return self._live2d_action_play(str(params.get("id") or ""))
        if action == "live2d_illustration_play":
            renderer = self._live2d_renderer()
            error = (renderer.preview_illustration(str(params.get("scene_id") or ""))
                     if renderer else "当前不是 Live2D 渲染器")
            return {"ok": not error, "error": error}
        if action == "live2d_model_action_play":
            return self._live2d_model_action_play(str(params.get("key") or ""))
        if action == "live2d_preview":
            return self._live2d_preview(params.get("bundle"), str(params.get("scene_id") or ""))
        return {"ok": False, "error": "未知动作：%s" % action}

    #  Live2D：模型 / 场景 / 动作配置
    def _live2d_models(self) -> list:
        """可用的 Live2D 模型列表（当前用的那个标记 current）。"""
        from app.core.configuration.live2d_config import list_models
        root = _attr(self, "root")
        if root is None:
            return []
        cfg = _attr(self, "cfg")
        current = ""
        if cfg is not None:
            current = str(getattr(cfg.pet.live2d, "model_dir", "") or "")
        return list_models(Path(root) / "assets" / "live2d", current)

    def _live2d_switch_model(self, rel_path: str) -> dict:
        """持久化所选模型并立即重建渲染器，异步等首帧就绪。"""
        rel_path = str(rel_path or "").strip().replace("\\", "/")
        if not rel_path:
            return {"ok": False, "error": "没给模型路径"}
        base = (Path(self.root) / "assets" / "live2d").resolve()
        target = (Path(self.root) / rel_path).resolve()
        if not _is_under(target, base):
            return {"ok": False, "error": "模型路径不在 assets/live2d 里"}
        if not target.is_dir() or not list(target.glob("*.model3.json")):
            return {"ok": False, "error": "那目录里没有 *.model3.json"}
        from app.core.configuration.config import save_config_sections
        save_config_sections(Path(self.root) / "config.yaml", {"pet": {"live2d": {
            **self.cfg.pet.live2d.model_dump(), "model_dir": rel_path}}})
        self.cfg.pet.live2d.model_dir = rel_path
        self.pet.retry_live2d(target)
        return {"ok": self.pet.lifecycle != "recovery", "path": rel_path, "restart": False,
                "note": "正在加载模型" if self.pet.lifecycle != "recovery" else self.pet.recovery_reason}

    def _write_yaml_section(self, section: dict) -> None:
        """把一段配置写进 config.yaml（保留文件里其它内容）。"""
        path = Path(self.root) / "config.yaml"
        try:
            import yaml
            raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except Exception:  # noqa: BLE001
            log.exception("读 config.yaml 失败")
            return
        for key, value in (section or {}).items():
            if isinstance(value, dict) and isinstance(raw.get(key), dict):
                raw[key].update(value)
            else:
                raw[key] = value
        try:
            path.write_text(yaml.safe_dump(raw, allow_unicode=True, sort_keys=False),
                            encoding="utf-8")
        except Exception:  # noqa: BLE001
            log.exception("写 config.yaml 失败")

    @staticmethod
    def _motion_error(renderer, selection):
        from app.infra.rendering.state_motion import MOTION_SCENES
        if selection.motion and (getattr(renderer.profile, "name", "") != "超频猫猫"
                                 or selection.motion not in MOTION_SCENES | {"none"}):
            return "当前模型没有这个动作"
        if selection.hold_ms and not 400 <= selection.hold_ms <= 15000:
            return "时长应在 400 到 15000 毫秒之间"
        return ""

    def _live2d_scene_save(self, scene_id: str, bundle) -> dict:
        """保存一个触发场景的外观组合。"""
        from app.core.configuration.live2d_config import dict_to_bundle
        r = self._live2d_renderer()
        if r is None:
            return {"ok": False, "error": "当前不是 Live2D 渲染器"}
        from app.infra.rendering.live2d_scene import SCENE_IDS
        if scene_id not in SCENE_IDS:
            return {"ok": False, "error": "未找到这个触发场景"}
        selection = dict_to_bundle(bundle or {})
        error = self._motion_error(r, selection)
        if error:
            return {"ok": False, "error": error}
        r.set_scene_bundle(scene_id, selection)
        return {"ok": True, "scene_id": scene_id}

    def _live2d_scene_reset(self, scene_id: str) -> dict:
        """恢复一个触发场景的默认外观。"""
        r = self._live2d_renderer()
        if r is None:
            return {"ok": False, "error": "当前不是 Live2D 渲染器"}
        from app.infra.rendering.live2d_scene import SCENE_IDS
        if scene_id not in SCENE_IDS:
            return {"ok": False, "error": "未找到这个触发场景"}
        r.reset_scene_bundle(scene_id)
        return {"ok": True, "scene_id": scene_id}

    def _live2d_action_save(self, params: dict) -> dict:
        """新建 / 更新一个自定义动作。"""
        from app.core.configuration.live2d_config import dict_to_bundle
        r = self._live2d_renderer()
        if r is None:
            return {"ok": False, "error": "当前不是 Live2D 渲染器"}
        params = params or {}
        name = str(params.get("name") or "").strip() or "未命名动作"
        from app.core.configuration.live2d_config import hook_options
        hook = str(params.get("hook") or "").strip().lower()
        if hook not in {option["key"] for option in hook_options(r)}:
            return {"ok": False, "error": "当前模型没有这个触发方式"}
        bundle = dict_to_bundle(params.get("bundle") or {})
        bundle.hold_ms = int(params.get("hold_ms") or bundle.hold_ms or 1600)
        error = self._motion_error(r, bundle)
        if error:
            return {"ok": False, "error": error}
        if bundle.is_empty():
            return {"ok": False, "error": "请先选择动作或外观"}
        cid = str(params.get("id") or "")
        try:
            if cid:
                r.update_custom_action(cid, name=name, hook=hook, bundle=bundle,
                                       hold_ms=bundle.hold_ms)
            else:
                cid = r.add_custom_action(name, hook, bundle, bundle.hold_ms)["id"]
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "id": cid, "name": name}

    def _live2d_action_delete(self, cid: str) -> dict:
        r = self._live2d_renderer()
        if r is None:
            return {"ok": False, "error": "当前不是 Live2D 渲染器"}
        ok = r.remove_custom_action(cid)
        return {"ok": bool(ok), "id": cid}

    def _live2d_action_play(self, cid: str) -> dict:
        r = self._live2d_renderer()
        if r is None:
            return {"ok": False, "error": "当前不是 Live2D 渲染器"}
        if not r.scene_store.custom_by_id(cid):
            return {"ok": False, "error": "动作已删除，请重新读取"}
        if r._sleeping or r._dragging or r._thinking or r._paused:
            return {"ok": False, "error": "请在桌宠显示、醒来且交互结束后播放"}
        r.play_custom_action(cid)
        return {"ok": True, "id": cid}

    def _live2d_model_action_play(self, key: str) -> dict:
        """播放模型 profile 里定义的动作（挥手 / 招手 / 点头…）。"""
        r = self._live2d_renderer()
        if r is None:
            return {"ok": False, "error": "当前不是 Live2D 渲染器"}
        if r._sleeping or r._dragging or r._thinking or r._paused:
            return {"ok": False, "error": "请在桌宠显示、醒来且交互结束后播放"}
        key = key.strip()
        if not key:
            return {"ok": False, "error": "没给动作名"}
        try:
            actions = getattr(getattr(r, "profile", None), "actions", None) or {}
        except Exception:  # noqa: BLE001
            actions = {}
        if key not in actions and not r.scene_store.custom_by_hook(key):
            return {"ok": False, "error": "模型没有这个动作：%s" % key}
        r.play_animation(key)
        return {"ok": True, "key": key}

    def _live2d_preview(self, bundle, scene_id="") -> dict:
        """试穿一套外观（约 2.6 秒后恢复）。"""
        from app.core.configuration.live2d_config import dict_to_bundle
        r = self._live2d_renderer()
        if r is None:
            return {"ok": False, "error": "当前不是 Live2D 渲染器"}
        selection = dict_to_bundle(bundle or {})
        error = self._motion_error(r, selection)
        if error:
            return {"ok": False, "error": error}
        if selection.motion and selection.motion != "none" and not getattr(r, "illustrations_ready", False):
            return {"ok": False, "error": "动作素材未就绪，请先显示桌宠"}
        if r._sleeping or r._thinking or r._dragging or r._paused:
            return {"ok": False, "error": "请在桌宠醒来、回复完成或拖动结束后预览"}
        r.preview_bundle(selection, scene_id=scene_id)
        return {"ok": True}

    def _control_appearance(self) -> dict:
        """Live2D 外观：分类 chip + 触发场景配置 + 自定义动作 + 可绑钩子。

        不同模型的表情/发型/配件/手势条目不一样 —— 这里按当前模型给，
        场景配置存在 ``data/live2d_scenes/<模型目录名>.json``，换模型自动换一份。
        """
        from app.core.configuration.live2d_config import (action_configs, hook_options,
                                            item_labels, model_action_configs,
                                            scene_configs)
        r = self._live2d_renderer()
        if r is None:
            return {"available": False, "groups": [], "active": [],
                    "renderer": "live2d", "lifecycle": "recovery", "error": self.pet.recovery_reason, "scenes": [], "actions": [],
                    "hooks": [], "models": self._live2d_models()}
        try:
            groups = r.get_menu_groups()
        except Exception:  # noqa: BLE001
            groups = []
        try:
            active = sorted(r.get_active_items())
        except Exception:  # noqa: BLE001
            active = []
        return {
            "available": True,
            "groups": groups,
            "active": active,
            "renderer": "live2d",
            "model": str(getattr(r, "model_dir", "")),
            "modelName": str(getattr(getattr(r, "profile", None), "name", "") or ""),
            "labels": item_labels(r),
            "scenes": scene_configs(r),
            "actions": action_configs(r),
            "modelActions": model_action_configs(r),
            "sceneMotions": r.illustration_configs() if hasattr(r, "illustration_configs") else [],
            "hooks": hook_options(r),
            "models": self._live2d_models(),
        }

    def _control_avatars(self) -> list:
        """可选头像（预设 + 用户上传）。"""
        out = []
        root = Path(self.root) / "assets" / "avatars"
        for folder, label in (("presets", "预设"), ("uploads", "上传")):
            d = root / folder
            if not d.is_dir():
                continue
            for p in sorted(d.glob("*.png")):
                out.append({"path": str(p), "name": p.stem, "group": label})
        return out

    #: 防重复清理标记 —— aboutToQuit 可能被多条路径触发
    _cleanup_done = False

    #  退出
    def _on_about_to_quit(self) -> None:
        """退出前最终存档 + 收掉所有后台资源。"""
        if self.__class__._cleanup_done:
            return
        self.__class__._cleanup_done = True
        log.info("=== 退出清理开始 ===")
        if getattr(self, "_mobile", None):
            self._mobile.stop()
        if getattr(self, "_temporary", None):
            self._temporary.close()
        if getattr(self, "_wake", None):
            self._close_wake()
        if getattr(self, "_chat_window", None) is not None:
            if self._chat_window.asr:
                self._chat_window.asr.cancel_recording()
            self._chat_window.stop_reading()
            self._chat_window.finish_background_runs()
        if getattr(self, "hotkeys", None):
            self._desktop_recording = False
            self.hotkeys.close()
        # 闹钟 + 提示音
        alarm = getattr(self, "alarm", None)
        if alarm is not None:
            try:
                alarm.shutdown()
            except Exception:  # noqa: BLE001
                log.debug("关闭报警窗失败", exc_info=True)
        try:
            from app.modules.voice.alarm_sound import stop_all
            stop_all()
        except Exception:  # noqa: BLE001
            pass

        # 渲染器（Live2D HTTP server + sprite 动画线程）
        renderer = getattr(self.pet, "renderer", None)
        if renderer is not None:
            try:
                renderer.shutdown()
                log.info("  renderer.shutdown OK")
            except Exception:  # noqa: BLE001
                log.warning("  renderer.shutdown 失败", exc_info=True)

        # 桌宠控制 HTTP server
        csrv = getattr(self, "control_server", None)
        if csrv is not None:
            try:
                csrv.stop()
                log.info("  control_server.stop OK")
            except Exception:  # noqa: BLE001
                log.warning("  control_server.stop 失败", exc_info=True)

        # Brain MCP server 子进程
        try:
            self.brain.shutdown_mcp()
            log.info("  brain.shutdown_mcp OK")
        except Exception:  # noqa: BLE001
            log.warning("  brain.shutdown_mcp 失败", exc_info=True)

        # Dashboard / Demo 子进程 terminate（在 App 上）
        try:
            from app.core.qt.qt_compat import QApplication
            app_ref = getattr(QApplication.instance(), "_desktop_pet_app", None)
            if app_ref is not None:
                for _attr in ("_dashboard_pid", "_demo_pid"):
                    _pid = getattr(app_ref, _attr, None)
                    if _pid:
                        try:
                            import psutil
                            psutil.Process(_pid).terminate()
                            log.info(f"  {_attr}={_pid} terminated OK")
                        except Exception:  # noqa: BLE001
                            pass
                # App 上的无父 QTimer
                for _t in ("_state_tick", "_tts_cache_timer"):
                    _timer = getattr(app_ref, _t, None)
                    if _timer is not None:
                        try:
                            _timer.stop()
                        except Exception:  # noqa: BLE001
                            pass
        except Exception:  # noqa: BLE001
            log.debug("  App ref 清理跳过", exc_info=True)

        # 先停止请求，再排空已接受的反馈并最终存档。
        try:
            self.runtime_service.close()
        except Exception:
            log.exception("聊天服务关闭失败")
        # 状态最终存档
        try:
            self.state_mgr.on_about_to_quit()
            log.info("  state_mgr.on_about_to_quit OK")
        except Exception:  # noqa: BLE001
            log.warning("  state_mgr.on_about_to_quit 失败", exc_info=True)

        log.info("=== 退出清理完成 ===")

    def _quit(self) -> None:
        """退出应用。"""
        from app.core.qt.qt_compat import QApplication
        QApplication.instance().quit()
