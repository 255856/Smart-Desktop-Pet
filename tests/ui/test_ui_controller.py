"""回归测试：UIController 的关键信号路由 + 行为函数。"""
from __future__ import annotations
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest


# 让 _init_model_config_ui 等要 SettingsWindow 的调用全 no-op
# （SettingsWindow 在 QT offscreen 下需要完整构建）
@pytest.fixture
def qapp():
    from app.core.qt.qt_compat import QApplication
    app = QApplication.instance() or QApplication([])
    yield app


def _make_cfg():
    """构造 Config 桩（不动 yaml 解析，只给字段赋值）。"""
    cfg = MagicMock()
    # llm 的值会被灌进设置中枢（要 json 化）→ MagicMock 序列化不了，
    # 这里给**真实标量**（重构后 settings_store.set_many 走 JSON）。
    cfg.llm.base_url = "https://example.invalid/v1"
    cfg.llm.api_key = "test-key"
    cfg.llm.model = "test-model"
    cfg.llm.temperature = 0.8
    cfg.llm.max_tokens = 2048
    cfg.llm.timeout = 60
    cfg.llm.stream = True
    cfg.character = MagicMock()
    cfg.character.name = "测试角色"
    cfg.character.persona = ""
    cfg.character.tts_engine = "edge"
    cfg.character.tts_voice = "zh-CN-XiaoxiaoNeural"
    cfg.character.minimax_voice_id = ""
    cfg.character.gptsovits_url = ""
    cfg.character.gptsovits_ref_audio = ""
    cfg.character.gptsovits_prompt_text = ""
    cfg.brain.proactive_min_minutes = 25
    cfg.brain.proactive_max_minutes = 45
    cfg.brain.proactive_enabled = False
    cfg.window.always_on_top = True
    cfg.pet.renderer = "sprite"
    cfg.pet.live2d.hide_watermark = True
    return cfg


def _make_state_mgr():
    sm = MagicMock()
    state = MagicMock()
    state.stats_summary.return_value = "Lv.50 健康"
    state.money = 100.0
    state.has_checked_in_today.return_value = False
    sm.state = state
    return sm


def _make_pet():
    pet = MagicMock()
    pet.show_bubble = MagicMock()
    pet.hide = MagicMock()
    pet.show = MagicMock()
    pet.animator = MagicMock()
    pet.animator.trigger_scene = MagicMock()
    pet.is_random_stickers_enabled.return_value = True
    pet.get_sticker_options.return_value = {"size": 120, "rotation": 45, "min_s": 40, "max_s": 120, "duration_s": 4}
    pet.renderer = MagicMock()
    pet.renderer.max_fps = 30
    return pet


def _make_tts():
    tts = MagicMock()
    tts.speak = MagicMock()
    return tts


def _make_brain():
    brain = MagicMock()
    brain.bubble_requested = MagicMock()
    brain.bubble_cleared = MagicMock()
    brain.animation_requested = MagicMock()
    brain.remark_ready = MagicMock()
    brain.alarm_fired = MagicMock()
    brain.emotion_hint = MagicMock()
    return brain


def _make_motion():
    return MagicMock()


@pytest.fixture
def controller(qapp, tmp_path):
    """构造 UIController，所有依赖 mock 掉。

    设置面板已删 —— 设置中枢（SettingsService）用真的，只是把落盘
    指到临时目录；TrayController 不构造真实实例（offscreen Qt 复杂）。
    """
    root = tmp_path
    cfg = _make_cfg()
    state_mgr = _make_state_mgr()
    pet = _make_pet()
    tts = _make_tts()
    brain = _make_brain()
    motion = _make_motion()

    from app.core.configuration.settings_store import SettingsStore
    real_init = SettingsStore.__init__

    def _tmp_init(self, path="settings.json"):
        real_init(self, tmp_path / "settings.json")

    with patch("app.ui.ui_controller.TrayController", return_value=MagicMock()), \
         patch("app.ui.ui_controller.QTimer") as mock_timer_cls, \
         patch.object(SettingsStore, "__init__", _tmp_init):
        mock_timer = MagicMock()
        mock_timer_cls.return_value = mock_timer

        from app.ui.ui_controller import UIController
        ctrl = UIController(
            root=root, cfg=cfg, state_mgr=state_mgr,
            pet=pet, tts=tts, brain=brain, motion=motion,
        )
    yield ctrl


def test_stream_setting_keeps_current_model_config(controller):
    controller.settings_store.set("model_api_key", "stale-key")
    controller.cfg.llm.api_key = "current-key"
    controller.cfg.llm.base_url = "https://current.example/v1"
    controller._apply_settings_changed({"model_stream": False})
    assert controller.cfg.llm.stream is False
    assert controller.cfg.llm.api_key == "current-key"
    assert controller.cfg.llm.base_url == "https://current.example/v1"


def test_reply_and_proactive_emotions_share_renderer_entrypoint(controller):
    from app.modules.voice.character import Emotion
    controller._on_chat_reply_ready("你好", Emotion.SAD, False)
    controller.pet.animator.set_chat_emotion.assert_called_with("sad")
    controller._on_proactive_emotion(Emotion.SHY)
    controller.pet.animator.set_chat_emotion.assert_called_with("shy")


def test_chat_opens_before_model_dependencies_are_loaded(controller, tmp_path, monkeypatch):
    import builtins
    from app.agents.runtime.langchain_config import LangChainAgentConfig
    from app.ui import ui_controller

    controller.root = tmp_path
    controller._chat_window = None
    controller.runtime_service = MagicMock()
    controller.cfg.brain.langchain = LangChainAgentConfig(checkpoint_db="data/checkpoints.db")
    chat = MagicMock()
    monkeypatch.setattr(ui_controller, "ChatWindow", chat)
    monkeypatch.setattr("app.agents.runtime.trace.TraceRecorder", MagicMock())
    original_import = builtins.__import__

    def import_without_langchain(name, *args, **kwargs):
        if name == "app.agents.runtime.langchain_agent" or name.startswith(("langchain", "langgraph")):
            raise ModuleNotFoundError(name)
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", import_without_langchain)
    controller._show_chat_window()
    assert controller._chat_window is chat.return_value
    assert isinstance(chat.call_args.kwargs["langchain_cfg"], LangChainAgentConfig)
    chat.return_value.show.assert_called_once()


def test_hidden_chat_is_reused_with_pending_audio_and_draft(controller, monkeypatch):
    from app.ui import ui_controller
    existing = MagicMock()
    existing.isVisible.return_value = False
    controller._chat_window = existing
    factory = MagicMock(side_effect=AssertionError("隐藏窗口必须复用"))
    monkeypatch.setattr(ui_controller, "ChatWindow", factory)
    controller._show_chat_window()
    assert controller._chat_window is existing
    existing.show.assert_called_once()
    existing.activateWindow.assert_called_once()
    factory.assert_not_called()


# =============================================================================
# _fire_alarm —— 闹钟/提醒到点统一处理（覆盖置顶窗 + 提示音 + 系统通知）
# =============================================================================

class TestFireAlarm:
    """闹钟到点要做的四件事：
        桌宠气泡（顺带播 reminder 动画）
        置顶闹钟窗（alarm.fire）
        循环系统提示音（alarm.sound=True 已经包含）
        Windows 系统通知（toast.show）

        测试要穿透到 alarm.fire 和 toast.show 的实际调用，
        防止「其中任意一件漏做」（实测 2026-09-23 countdown 静默无声就是这条漏了）。
    """

    def test_fire_calls_bubble_animation_alarm_and_toast(self, controller, monkeypatch):
        toast_calls = []
        monkeypatch.setattr("app.core.qt.toast.show",
                             lambda kind, text: toast_calls.append((kind, text)))

        # 注入 mock alarm
        controller.alarm = MagicMock()
        controller.alarm.fire = MagicMock()

        controller._fire_alarm("吃药", kind="⏰ 提醒")

        # 桌宠气泡
        controller.pet.show_bubble.assert_called_once()
        bubble_text = controller.pet.show_bubble.call_args[0][0]
        assert "吃药" in bubble_text
        assert "提醒" in bubble_text

        # 动画触发（reminder 场景）
        controller.pet.animator.trigger_scene.assert_called_with("reminder")

        # 置顶闹钟窗（关键：sound=True；speak=True 让桌宠朗读提醒）
        controller.alarm.fire.assert_called_once_with(
            "吃药", kind="⏰ 提醒", sound=True, speak=True,
        )

        # 系统通知
        assert len(toast_calls) == 1
        assert toast_calls[0] == ("⏰ 提醒", "吃药")

    def test_fire_continues_when_animation_fails(self, controller, monkeypatch):
        """动画 trigger_scene 抛异常时，其他三件仍要做完（不能整条失败）。"""
        controller.pet.animator.trigger_scene.side_effect = RuntimeError("simulated")
        controller.alarm = MagicMock()
        monkeypatch.setattr("app.core.qt.toast.show",
                             lambda kind, text: None)
        # 不应抛异常
        controller._fire_alarm("喝水")
        controller.alarm.fire.assert_called_once()
        controller.pet.show_bubble.assert_called_once()


# =============================================================================
# _on_eat_requested / _on_food_selected —— 投喂流程
# =============================================================================

class TestFeeding:

    def test_only_settled_food_plays_eating(self, controller):
        controller.pet._animate.reset_mock()
        with patch("app.modules.pet.works.apply_food", side_effect=[False, True]):
            controller._on_food_selected("饼干")
            controller.pet._animate.assert_not_called()
            controller._on_food_selected("饼干")
        controller.pet._animate.assert_called_once_with("play_eat")

    def test_eat_requested_grows_state(self, controller):
        """右键喂食 → state_mgr.on_eat_requested → 桌宠气泡「吃饱啦~」。"""
        controller._on_eat_requested()
        controller.state_mgr.on_eat_requested.assert_called_once()
        controller.pet.show_bubble.assert_called_once()
        assert "吃饱啦" in controller.pet.show_bubble.call_args[0][0]

    def test_food_selected_falls_back_to_generic_eat_when_item_missing(self, controller):
        """指定食物（找不到）→ 退回通用 on_eat_requested。"""
        controller.brain.items.by_name.return_value = None
        controller._on_food_selected("不存在的食物")
        controller.state_mgr.on_eat_requested.assert_called_once()

    def test_food_selected_speaks_when_apply_food_fails(self, controller):
        """找到食物但 apply_food 失败（钱不够）→ _pet_speak 兜底。"""
        # apply_food 在 _on_food_selected 内 from app.modules.pet.works import apply_food，
        # 所以 patch 模块级 works.apply_food
        controller.brain.items.by_name.return_value = MagicMock()
        with patch("app.modules.pet.works.apply_food", return_value=False):
            controller._on_food_selected("可乐")
        # 内部 _pet_speak 也会触发 pet.show_bubble
        controller.pet.show_bubble.assert_called()

    def test_food_selected_no_items_attr(self, controller):
        """brain 没有 items 属性（rare edge）→ 退回通用。"""
        controller.brain = MagicMock(spec=["bubble_requested", "bubble_cleared",
                                         "animation_requested", "remark_ready",
                                         "alarm_fired", "emotion_hint"])
        controller._on_food_selected("可乐")
        controller.state_mgr.on_eat_requested.assert_called_once()


def test_care_actions_only_follow_changes_of_band(controller):
    from app.modules.pet.feedback import StateSnapshot
    from app.modules.pet.state import PetState
    pet = controller.pet
    state = PetState(feeling=50, strength_food=50)
    pet._animate.reset_mock()
    for strength, food, mood in [(80, 50, 50), (25, 50, 50), (34, 50, 50),
                                 (29, 15, 80), (60, 15, 80), (60, 20, 80),
                                 (60, 60, 80), (60, 60, 85)]:
        state.strength, state.strength_food, state.feeling = strength, food, mood
        controller._on_state_expression(StateSnapshot.from_state(state))
    assert [c.args[1] for c in pet._animate.call_args_list if c.args[0] == "trigger_scene"] == [
        "low_energy", "hungry", "cheerful"]


def test_wake_word_greets_once_but_follow_up_does_not(controller):
    controller._wake = MagicMock()
    controller._prepare_desktop_chat = MagicMock()
    controller.pet._animate.reset_mock()
    for state in ("ready", "listening", "recognizing", "follow", "listening", "recognizing"):
        controller._wake_status(state)
    controller.pet._animate.assert_called_once_with("trigger_scene", "voice_wake")
    controller._wake = None


def test_rest_mode_enters_and_leaves_sleep_only_once(controller):
    from app.ui.companion_modes import REST, MEETING, DAILY
    controller.pet._animate.reset_mock()
    controller._configure_wake = MagicMock()
    for mode in (REST, REST, MEETING, DAILY):
        controller._choose_mode(mode, save=False)
    assert [c.args for c in controller.pet._animate.call_args_list] == [("set_sleep",), ("set_wake",)]


def test_idle_on_a_fresh_save_starts_once_after_half_an_hour(controller, monkeypatch):
    anim = controller.pet.animator
    anim.is_expression_busy.return_value = anim.is_sleeping.return_value = False
    controller.state._last_interact_ts = 0
    monkeypatch.setattr("app.ui.ui_controller.is_night", lambda now: False)
    with patch("app.ui.ui_controller.time.time", return_value=controller._idle_since + 1801):
        controller._check_env_scenes()
        controller._check_env_scenes()
        anim.trigger_scene.assert_called_once_with("idle_lonely")
        controller.state._last_interact_ts = controller._idle_since + 1800
        controller._check_env_scenes()
    anim.end_idle_scene.assert_called_once()


# =============================================================================
# _speak_alarm —— 闹钟 TTS 播报（TTS 不可用 / 失败兜底）
# =============================================================================

class TestSpeakAlarm:

    def test_speak_calls_tts_when_available(self, controller):
        controller.tts.speak = MagicMock()
        controller._speak_alarm("吃药")
        controller.tts.speak.assert_called_once_with("吃药")

    def test_speak_silent_when_tts_is_none(self, controller):
        """TTS 不可用 → 不能抛异常（打扰主人）。"""
        controller.tts = None
        # 不应抛
        controller._speak_alarm("吃药")

    def test_speak_silent_when_tts_speak_raises(self, controller):
        """TTS.speak 失败（音频抽风）→ 不能冒上来。"""
        controller.tts.speak.side_effect = RuntimeError("audio device busy")
        controller._speak_alarm("吃药")  # 不应抛

    def test_fire_alarm_invokes_speak_via_alarm_presenter(self, controller):
        """_fire_alarm 调 alarm.fire 时把 speak=True 传下去——桌宠到点要朗读提醒。
        """
        controller.alarm = MagicMock()
        controller._fire_alarm("吃药")
        kwargs = controller.alarm.fire.call_args.kwargs
        assert kwargs["speak"] is True, "主人明确要求「希望桌宠朗读提醒」后 _fire_alarm 必须 speak=True"


# =============================================================================
# 信号路由 —— 直接调内部 handler，验证真实副作用
# =============================================================================

class TestSignalRouting:
    """替代 MagicMock emit 的方案：直接调 _on_xxx，因为 signal MagicMock 不真触发 Qt。

    真正的「信号连接是活的」由 Qt 自身保证（PyQt 已连桥），我们测的是「handler 是否做了正确的事」。
    """

    def test_on_food_low_triggers_pet_bubble(self, controller):
        """state_mgr.food_low 信号 → _on_food_low → pet.show_bubble。"""
        controller._on_food_low()
        controller.pet.show_bubble.assert_called_once()
        text = controller.pet.show_bubble.call_args[0][0]
        assert "饿" in text or "喵" in text

    def test_on_reminder_triggered_uses_alarm_pipeline(self, controller, monkeypatch):
        """reminder_fired → _on_reminder_triggered → _fire_alarm（走完整闹钟通道）。"""
        controller.alarm = MagicMock()
        monkeypatch.setattr("app.core.qt.toast.show",
                             lambda kind, text: None)
        controller._on_reminder_triggered("吃药")
        controller.alarm.fire.assert_called_once()
        # 验证 kind 是「闹钟到点」（不是「倒计时结束」）
        kind = controller.alarm.fire.call_args.kwargs.get("kind", "")
        assert "闹钟" in kind or "提醒" in kind

    def test_on_alarm_fired_passes_text_through(self, controller, monkeypatch):
        """brain.alarm_fired（countdown 到点）→ _on_alarm_fired → _fire_alarm。"""
        controller.alarm = MagicMock()
        monkeypatch.setattr("app.core.qt.toast.show",
                             lambda kind, text: None)
        controller._on_alarm_fired("煮面时间到", kind="⏰ 倒计时结束")
        controller.alarm.fire.assert_called_once_with(
            "煮面时间到", kind="⏰ 倒计时结束", sound=True, speak=True,
        )


def test_alarm_inbox_tracks_completion_and_snooze(controller, tmp_path, monkeypatch):
    from app.modules.notifications.repository import NotificationStore
    controller.notifications = NotificationStore(tmp_path / "inbox.db")
    monkeypatch.setattr("app.core.qt.toast.show", lambda *args: None)
    controller.settings.update({"reminder_sound": False, "reminder_speech": False})
    try:
        controller._fire_alarm("喝水")
        first = controller._alarm_notification_id
        assert controller.notifications.get(first)["handled_at"] is None
        controller.alarm.window._on_ok()
        assert controller.notifications.get(first)["read_at"]
        assert controller.notifications.get(first)["handled_at"]
        controller._fire_alarm("休息")
        second = controller._alarm_notification_id
        controller.alarm.window.snooze_btn.click()
        assert controller.alarm.has_pending_snooze()
        assert controller.notifications.get(second)["handled_at"]
        controller.alarm._on_snooze_fire()
        third = controller._alarm_notification_id
        assert third != second and controller.notifications.get(third)["handled_at"] is None
        assert not controller.alarm.window._rering.isActive()
    finally:
        controller.alarm.shutdown()


def test_quiet_growth_notifications_are_saved_without_bubble_or_speech(controller, tmp_path):
    from app.modules.notifications.repository import NotificationStore
    controller.notifications = NotificationStore(tmp_path / "inbox.db")
    controller.settings.update({"notification_quiet": True})
    controller.pet.show_bubble.reset_mock()
    controller.tts.speak.reset_mock()
    controller._on_pet_level_up(2)
    assert controller.notifications.list()["total"] == 1
    controller.pet.show_bubble.assert_not_called()
    controller.tts.speak.assert_not_called()


def test_home_checkin_uses_existing_reward_and_exposes_current_status(controller):
    controller.state.daily_checkin.return_value = (True, 100.0)
    assert controller._companion_snapshot()["checked_in"] is False
    result = controller._control_action("checkin", {})
    assert result["ok"] and "+100" in result["message"]
    controller.state.daily_checkin.assert_called_once_with(reward=100.0)
    controller.state.has_checked_in_today.return_value = True
    assert controller._companion_snapshot()["checked_in"] is True


def test_home_pet_panel_action_opens_native_panel(controller):
    result = controller._control_action("open_pet_panel", {})
    assert result["ok"]
    controller.pet._show_pet_panel.assert_called_once()


def test_outfit_choice_is_saved_per_model_and_restored_from_disk(controller, tmp_path):
    from app.core.configuration.settings_store import SettingsStore
    r = controller.pet.renderer
    r.get_renderer_type.return_value = 'live2d'
    r.model_dir = tmp_path / 'model-a'
    r.export_appearance.return_value = {'hair':['short'], 'outfit':['hat']}
    controller._on_live2d_item_activated('outfit', 'hat')
    saved = SettingsStore(controller.settings_store.path)
    key = str(r.model_dir.resolve())
    assert saved.get('live2d_appearance')[key] == r.export_appearance.return_value
    controller.settings_store = saved
    controller._restore_live2d_appearance()
    r.restore_appearance.assert_called_with({'hair':['short'], 'outfit':['hat']})
    r.model_dir = tmp_path / 'model-b'
    controller._restore_live2d_appearance()
    r.restore_appearance.assert_called_with({})


def test_proactive_is_persisted_before_chat_is_opened(controller):
    from app.modules.chat.chat_store import ChatStore
    controller._chat_window = None
    controller._on_proactive_remark("记得起来活动一下。")
    stored = ChatStore(controller.root / "data/chat_history.db", legacy_json=None).all()
    assert [m.content for m in stored] == ["记得起来活动一下。"]
    assert controller._chat_window is None
    controller.runtime_service.snapshot_provider = None
    assert controller.runtime_service.get_state()["proactive"]["text"] == "记得起来活动一下。"


def test_reminder_delete_persists_and_disarms_system_alarm(controller, tmp_path, monkeypatch):
    from app.modules.reminders.service import ReminderStore
    from app.core.platform import win_alarm
    store = ReminderStore(tmp_path / "reminders.db")
    item = store.add(3600, "测试提醒")
    controller.state_mgr.reminders = store
    disarmed = []
    monkeypatch.setattr(win_alarm, "disarm_key", lambda key: disarmed.append(key) or True)
    result = controller._control_action("reminder_delete", {"reminder_id": item.id})
    assert result["ok"] and not store.list()
    assert disarmed == [item.id]
    assert not ReminderStore(tmp_path / "reminders.db").list()


def test_reminder_failed_save_keeps_reminder_and_system_alarm(controller, tmp_path, monkeypatch):
    from app.modules.reminders.service import ReminderStore
    from app.core.platform import win_alarm
    store = ReminderStore(tmp_path / "reminders.db")
    item = store.add(3600, "测试提醒")
    controller.state_mgr.reminders = store
    monkeypatch.setattr(store, "_save", lambda: False)
    disarmed = []
    monkeypatch.setattr(win_alarm, "disarm_key", lambda key: disarmed.append(key))
    result = controller._control_action("reminder_delete", {"reminder_id": item.id})
    assert not result["ok"] and "保存失败" in result["error"]
    assert store.list()[0].id == item.id and not disarmed


def test_quick_chat_keeps_main_window_hidden_and_draft(controller):
    cw = MagicMock()
    cw._generating = False
    cw.llm_cfg.api_key = "test-key"
    controller._chat_window = cw
    assert controller._on_quick_chat_sent("早安")
    cw._quick_send.assert_called_once_with("早安")
    cw.show.assert_not_called()
    cw.input_edit.setText.assert_not_called()
    controller.pet._chat_input.clear.assert_called_once()
    cw._generating = True
    assert not controller._on_quick_chat_sent("下一句")
    cw._quick_send.assert_called_once()
    controller.pet._chat_input.clear.assert_called_once()
    controller.pet.quick_feedback.assert_called_once()


def test_shortcuts_require_specific_modifiers():
    from app.ui.desktop_hotkeys import parse_shortcut
    assert parse_shortcut(" Alt + Q ") == (1, ord("Q"))
    assert parse_shortcut("ctrl+alt+enter") == (3, 13)
    for key in ("Q", "Alt+Alt+Q", "Alt+滚轮", "Alt+", "Shift+Ctrl"):
        with pytest.raises(ValueError):
            parse_shortcut(key)


def test_meeting_mutes_bubbles_audio_and_wake(controller, monkeypatch):
    from app.ui.companion_modes import MEETING, DAILY, GAME
    controller._choose_mode(MEETING)
    assert controller.pet.private_mode and controller.tts.silent_mode
    assert controller._proactive_environment()["dnd"]
    controller.alarm = MagicMock()
    controller._fire_alarm("私密标题")
    controller.alarm.fire.assert_not_called()
    assert "私密标题" not in str(controller.tray.notify.call_args)
    controller._choose_mode(DAILY)
    assert not controller.pet.private_mode and not controller.tts.silent_mode
    controller._choose_mode(GAME)
    controller.pet.hide.assert_called()
    controller._choose_mode(DAILY)
    controller.pet.show.assert_called()


def test_pet_position_negative_monitor_and_unplugged_screen():
    from app.core.qt.qt_compat import QPoint, QRect, QSize
    from app.ui.companion_modes import safe_position
    first = QRect(0, 0, 1920, 1080)
    second = QRect(-1680, 0, 1680, 1050)
    pos = QPoint(-800, 550)
    size = QSize(400, 400)
    assert safe_position(pos, size, [first, second]) == pos
    assert safe_position(pos, size, [first]) == QPoint(0, 550)


def test_remark_cap_and_backoff(controller):
    from datetime import datetime
    import time
    record = dict(day=datetime.now().date().isoformat(), count=2, unanswered=2, last_remark=time.time())
    controller.state.feedback_ledger = {"proactive": record}
    assert controller._quiet_for_remark()
    record["last_remark"] -= 5401
    assert not controller._quiet_for_remark()
    controller.settings_store.set("daily_remark_limit", 2)
    assert controller._quiet_for_remark()


def test_temporary_chat_discards_history_and_late_replies(qapp):
    from app.ui.temporary_chat import TemporaryChat
    from threading import Event
    dialog = TemporaryChat(None)
    token = Event()
    dialog.show()
    dialog.pending = token
    dialog.history.append({"role": "user", "content": "临时文字"})
    dialog.redraw()
    dialog.entry.setText("草稿")
    dialog.close()
    dialog.receive(token, "迟到的文字", True)
    assert token.is_set()
    assert not dialog.history and not dialog.view.toPlainText() and not dialog.entry.text()


def test_dropping_text_requires_manual_send(controller):
    chat = MagicMock()
    controller._chat_window = chat
    controller._stage_composer("只预览")
    chat.input_edit.insertPlainText.assert_called_once_with("只预览")
    chat._on_send.assert_not_called()
    chat._quick_send.assert_not_called()


def test_meeting_hides_existing_alarm_and_keeps_snooze_private(controller):
    from app.ui.companion_modes import MEETING
    alarm = controller.alarm
    alarm.fire("先提醒一次", sound=False, speak=False)
    assert alarm.is_showing()
    cw = controller._chat_window = MagicMock(_mic_busy=False)
    controller._choose_mode(MEETING)
    assert not alarm.is_showing()
    cw._memory_dlg.hide.assert_called_once()
    cw._close_confirm_box.assert_called_once()
    cw.hide.assert_called_once()
    alarm._schedule_snooze(60000, "延后提醒内容", "提醒")
    alarm._snooze.stop()
    alarm._on_snooze_fire()
    assert not alarm.is_showing()
    assert "延后提醒内容" not in str(controller.tray.notify.call_args)
    alarm.shutdown()


def test_zero_daily_limit_before_first_remark(controller):
    controller.state.feedback_ledger = {}
    controller.settings_store.set("daily_remark_limit", 0)
    assert controller._quiet_for_remark()


def test_temporary_chat_retry_and_session_context(qapp, monkeypatch):
    from app.agents.llm import provider
    from app.ui.temporary_chat import TemporaryChat
    from types import SimpleNamespace
    import time

    calls = []
    class FakeModel:
        def __init__(self, cfg):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            pass

        async def complete(self, messages, *, cancel_check):
            assert not cancel_check()
            calls.append([m["content"] for m in messages])
            if len(calls) == 1:
                raise RuntimeError("模拟失败")
            return SimpleNamespace(text="收到")

    monkeypatch.setattr(provider, "LangChainModelProvider", FakeModel)
    dlg = TemporaryChat(None)
    dlg.show()
    for text in ("第一句", "第一句", "第二句"):
        dlg.entry.setText(text)
        dlg.submit()
        dlg.submit()
        deadline = time.monotonic() + 3
        while dlg.pending and time.monotonic() < deadline:
            qapp.processEvents()
            time.sleep(.005)
        assert dlg.pending is None and dlg.send.isEnabled()
        if len(calls) == 1:
            assert dlg.entry.text() == text and not dlg.history
    assert calls == [["第一句"], ["第一句"], ["第一句", "收到", "第二句"]]
    dlg.close()
    assert not dlg.history


def test_rebinding_hold_key_discards_audio(controller):
    cw = controller._chat_window = MagicMock()
    controller._desktop_recording = True
    controller.hotkeys.release.start()
    controller._bind_hotkeys()
    cw.cancel_microphone.assert_called_once()
    cw._on_mic_released.assert_not_called()
    assert not controller._desktop_recording


@pytest.mark.parametrize("hands_free,finished,expected", [(True, True, True), (True, False, False),
                                                        (False, True, False)])
def test_only_finished_hands_free_turn_listens_for_followup(controller, hands_free, finished, expected):
    controller._wake = MagicMock()
    controller._hands_free = hands_free
    controller._chat_window = MagicMock(allow_follow_up=finished)
    controller._on_thinking_stopped()
    controller._wake.resume.assert_not_called()
    controller._on_streaming_done()
    controller._wake.resume.assert_called_once_with(expected)


def test_desktop_stop_prevents_followup(controller):
    controller._wake = MagicMock()
    controller._hands_free = True
    controller._chat_window = MagicMock(_generating=True, allow_follow_up=True)
    controller._stop_reply()
    controller._wake.resume.assert_not_called()
    controller._chat_window._on_stop.assert_called_once()
    controller._on_streaming_done()
    controller._wake.resume.assert_called_once_with(False)


def test_typing_before_voice_finishes_discards_queued_transcript(controller):
    controller._wake = MagicMock()
    controller._desktop_recording = True
    controller._chat_window = MagicMock(_mic_busy=True)
    controller._on_thinking_started()
    controller._chat_window.cancel_microphone.assert_called_once()
    controller._wake.suspend.assert_called_once()
    assert not controller._desktop_recording


def test_desktop_input_prepares_imports_without_reading_history_or_starting_chat(controller, monkeypatch):
    calls = []
    monkeypatch.setattr("app.ui.chat_window.prepare_chat_imports", lambda: calls.append(1))
    controller._prepare_desktop_chat("  ")
    controller.cfg.llm.api_key = ""
    controller._prepare_desktop_chat("打字")
    assert calls == []
    controller.cfg.llm.api_key = "test-key"
    controller._prepare_desktop_chat("打字")
    assert calls == [1] and controller._chat_window is None


@pytest.mark.parametrize("tts_enabled", [False, True])
def test_first_stream_text_ends_thinking_once_before_speech(controller, tts_enabled):
    from unittest.mock import call

    controller.tts.enabled = tts_enabled
    controller.pet.reset_mock()
    controller._on_thinking_started()
    controller._on_streaming_chunk("你")
    assert not controller._chat_thinking
    if tts_enabled:
        controller.pet.animator.set_talking.assert_not_called()
        controller._set_tts_talking(True)
    controller._on_streaming_chunk("你好")
    controller._on_thinking_stopped()
    assert controller.pet._animate.call_args_list == [call("set_thinking"), call("set_idle")]
    assert controller.pet.mock_calls.index(call._animate("set_idle")) < controller.pet.mock_calls.index(
        call.animator.set_talking(True))
    controller._on_streaming_done()
    if tts_enabled:
        controller._set_tts_talking(False)
    controller.pet.animator.set_talking.assert_called_with(False)


def test_xiangqi_settlement_and_close_only_release_own_thinking(controller):
    from unittest.mock import call

    controller.state.game_coin_remaining.return_value = 50.0
    controller._show_xiangqi()
    w = controller._xiangqi_window
    try:
        controller.pet.reset_mock()
        w.pet_mood.emit("thinking")
        w._give_up()
        assert controller.pet._animate.call_args_list == [call("set_thinking"), call("set_idle")]
        controller.pet.renderer.trigger_scene.assert_called_with("game_lose")
        assert controller.pet.mock_calls.index(call._animate("set_idle")) < controller.pet.mock_calls.index(
            call.renderer.trigger_scene("game_lose"))
        w._new_game()
        w.pet_mood.emit("thinking")
        controller._on_thinking_started()
        controller.pet._animate.reset_mock()
        w.close()
        controller.pet._animate.assert_not_called()
        controller._on_thinking_stopped()
        controller.pet._animate.assert_called_once_with("set_idle")
    finally:
        w.close()
