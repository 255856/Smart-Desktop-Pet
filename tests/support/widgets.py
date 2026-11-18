"""多组测试共用的假数据与控件。"""
from types import SimpleNamespace

from app.core.qt.qt_compat import Signal, QWidget


class PanelPet(QWidget):
    chat_requested = Signal()
    open_settings_requested = Signal()
    inbox_requested = Signal()
    checkin_requested = Signal()
    game_requested = Signal(str)

    def __init__(self):
        super().__init__()
        self.events = []
        self.checked = False
        self.active = set()
        self.animator = SimpleNamespace(
            set_emotion=lambda name: self.events.append(("emotion", name)),
            set_hairstyle=lambda name: self.events.append(("hair", name)),
            play_animation=lambda name: self.events.append(("play", name)),
            play_custom_action=lambda key: self.events.append(("custom", key)),
        )
        self.renderer = SimpleNamespace(
            get_renderer_type=lambda: "live2d",
            get_emotion_options=lambda: [("happy", "开心")],
            supports_hairstyles=lambda: True,
            get_hairstyle_options=lambda: [("short", "短发")],
            get_menu_groups=lambda: [{"id": "dress", "label": "配件", "items": [("hat", "帽子")]}],
            activate_menu_item=lambda group, key: self.active.add(key),
            get_active_items=lambda: self.active,
            get_play_options=lambda: [("wave", "挥手")],
            get_custom_actions=lambda: [{"id": "custom", "name": "比心"}],
        )
        self.companion_snapshot_fn = lambda: {"pet": {"level": 3, "money": 150, "feeling": 80, "strength_food": 65}}
        self.notification_summary_fn = lambda: {"items": [{"title": "一条真实通知"}], "counts": {"unread": 1}}
        self.checkin_status_fn = lambda: self.checked
        self.checkin_requested.connect(lambda: setattr(self, "checked", True))

    def _pet_name(self):
        return "测试桌宠"
