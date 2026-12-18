"""桌宠主窗口：宠物渲染、拖动、菜单、触摸交互。"""
from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from app.core.qt.qt_compat import (
    QColor, QCursor, QDragEnterEvent, QDragLeaveEvent,
    QDragMoveEvent, QDropEvent, QEvent, QHBoxLayout, QLabel,
    QMouseEvent, QPainter, QPainterPath, QPixmap, QPoint, QProgressBar,
    QRegion, QSize, Qt, QTimer, QWidget, QVBoxLayout, Signal, QLineEdit,
    QGraphicsDropShadowEffect, QTransform, event_global_pos, event_local_pos,
)
from app.core.pet_control import (
    PetPokeService, register_poke_handler, unregister_poke_handler,
)
from app.ui import ui_style

log = logging.getLogger(__name__)

# 令牌取不到时的兜底色（浅色主题的值）。
# 气泡尖角与阴影是在绘制路径上取色的：令牌名写错或表里缺了这一项，
# KeyError 冒进 Qt 事件循环会直接把窗口干掉 —— 宁可丑一点也不能崩。
_BUBBLE_BG_FALLBACK = "#FFFFFF"
_BUBBLE_BORDER_FALLBACK = "#E4DDD5"
_OVERLAY_FALLBACK = "#3A2E6E"


def _token_color(name: str, fallback: str) -> str:
    """取当前主题的令牌色值；取不到就回退到 fallback。

    令牌解析只在 QSS 里是自动的，QPainter 直接画色值 —— 这里要自己取实色。
    """
    try:
        from app.core.qt import ui_theme
        from app.core.qt.qt_compat import QApplication
        return ui_theme.current_token(name, QApplication.instance())
    except Exception:  # noqa: BLE001
        log.warning("取界面令牌 %s 失败，回退到 %s", name, fallback)
        return fallback




# 气泡左右留白：宽度上限 = 窗宽 - 留白（定位与纯函数共用同一份真源）
BUBBLE_PADDING = 24
# 极窄窗时的兜底下限；仍受「不超过窗宽」约束
BUBBLE_MIN_WIDTH = 80


def bubble_max_width(window_width: int, padding: int = BUBBLE_PADDING) -> int:
    """气泡允许的最大宽度：不超过桌宠窗宽（极窄窗也不越界）。"""
    width = int(window_width)
    return max(1, min(width, max(BUBBLE_MIN_WIDTH, width - int(padding))))


def bubble_geometry(window_width: int, label_width: int, padding: int = BUBBLE_PADDING) -> tuple[int, int]:
    """气泡在桌宠窗内的宽度与左边距。

    气泡是桌宠窗的子控件（窗体 setFixedSize），比窗宽的部分会被父窗裁掉，
    长台词就只剩中间一条。这里把宽度夹到窗宽以内（极窄窗也不越界），
    并保证左边距非负。
    """
    max_width = bubble_max_width(window_width, padding)
    width = min(int(label_width), max_width)
    return width, max(0, (int(window_width) - width) // 2)


# 触摸热区（在 sprite 坐标系内的相对比例，0.0-1.0）
@dataclass
class TouchArea:
    """触摸热区：相对比例坐标，sprite 尺寸变化无需改业务逻辑。"""
    name: str                                  # 'head'/ 'body'/ 'raise'/ 自定义
    locate: tuple[float, float] = (0.0, 0.0)   # (x, y) 左上角，相对比例
    size: tuple[float, float] = (1.0, 1.0)     # (w, h) 矩形，相对比例
    on_click: Optional[Callable[[], None]] = None    # 单击 / 双击 触发的回调
    on_press: Optional[Callable[[], None]] = None    # 长按才触发（VPet IsPress）
    is_press: bool = False
    priority: int = 0              # 同坐标命中时高 priority 优先

    def hit(self, sx: int, sy: int, sprite_size: tuple[int, int]) -> bool:
        """矩形命中检测。"""
        lx = self.locate[0] * sprite_size[0]
        lx = self.locate[0] * sprite_size[0]
        ly = self.locate[1] * sprite_size[1]
        lw = self.size[0] * sprite_size[0]
        lh = self.size[1] * sprite_size[1]
        return lx <= sx <= lx + lw and ly <= sy <= ly + lh


class HitZone:
    HEAD = "head"
    BODY = "body"
    RAISE = "raise"


class PetWindow(QWidget):
    """桌宠本体。"""
    chat_requested = Signal()
    inbox_requested = Signal()
    quit_requested = Signal()
    # 触摸反应事件（摸头 / 身体）：只表示「被摸了一下」，跟「拍一拍」分开
    reaction_requested = Signal(str)
    # 「拍一拍」事件：owner 定 —— 拍一拍**只**绑双击模型，参数是部位
    # （model = 双击模型）。单击热区不再算拍一拍。
    pat_requested = Signal(str)
    # 控制台触发「拍一拍」用的中转信号：HTTP 线程发它，Qt 排队回主线程
    # 处理（HTTP 线程不许碰控件 / 不许改状态）
    _pat_from_console = Signal(str)
    open_settings_requested = Signal()
    scale_changed = Signal(float)


    mouse_entered = Signal()
    mouse_left = Signal()

    # 喂食冷却：两次有效投喂最小间隔（秒），防止连点刷满状态
    FEED_COOLDOWN_S = 30.0

    # 「拍一拍」冷却：两次拍一拍最小间隔（秒）—— 连点会烦，给它一个自然的间隔
    PAT_COOLDOWN_S = 1.5
    # 「拍一拍」台词气泡停留时长（毫秒）
    PAT_BUBBLE_MS = 2600

    status_bar_toggled = Signal(bool)  # True = 显示，False = 隐藏

    # 桌宠显示 / 隐藏（托盘菜单靠它决定「显示桌宠」「隐藏桌宠」哪个该灰掉）
    visibility_changed = Signal(bool)   # True = 显示，False = 隐藏

    # 吃饭（右键菜单触发：播放吃饭动画 + 主程序涨饱食/体力）
    eat_requested = Signal()
    # 选中具体食物（右键「喂食」子菜单）：参数为食物名，由 UIController 应用状态
    food_selected = Signal(str)

    # 打开小游戏（参数为游戏 id，如 gomoku）
    game_requested = Signal(str)
    # 每日签到（每天一次 +100 金币）
    checkin_requested = Signal()

    # 快捷聊天输入（底部输入框发送消息）
    chat_input_sent = Signal(str)
    chat_input_edited = Signal(str)
    composer_requested = Signal(object)
    drag_finished = Signal()
    stop_requested = Signal()
    mic_pressed = Signal()
    mic_released = Signal()

    # sprite 设计尺寸（与生成器一致）
    DESIGN_SIZE = QSize(1000, 1000)

    # 滚轮/菜单缩放范围与步进（与设置面板滑块 20~100 保持一致）
    SCALE_MIN = 0.20
    SCALE_MAX = 1.00
    SCALE_STEP = 0.05
    SCALE_DEFAULT = 0.40

    def __init__(self, scale: float = 0.4,
                 always_on_top: bool = True,
                 live2d_model_dir: str | Path | None = None,
                 live2d_hide_watermark: bool = True,
                 live2d_random_exp_cfg: dict | None = None,
                 live2d_max_fps: int = 30,
                 live2d_idle_fps: int = 12,
                 live2d_scene_dir: str | Path | None = None,
                 foods_path: str | Path | None = None,
                 start_in_recovery: bool = False):
        super().__init__()
        # 计算窗口尺寸（sprite 设计尺寸 × 缩放）
        self._window_size = QSize(
            int(self.DESIGN_SIZE.width() * scale),
            int(self.DESIGN_SIZE.height() * scale),
        )
        self._scale = scale
        # 缩放防抖：拖滑杆时合并成一次（见 apply_display_size）
        self._scale_timer: Optional[QTimer] = None
        self._pending_scale = None

        self.lifecycle = "loading"
        self.recovery_reason = ""
        self.renderer = None
        self._renderer_options = dict(
            live2d_model_dir=Path(live2d_model_dir) if live2d_model_dir else None,
            live2d_hide_watermark=live2d_hide_watermark,
            live2d_random_exp_cfg=live2d_random_exp_cfg,
            live2d_max_fps=live2d_max_fps, live2d_idle_fps=live2d_idle_fps,
            live2d_scene_dir=Path(live2d_scene_dir) if live2d_scene_dir else None)
        from app.infra.rendering.renderer_factory import create_renderer, Live2DUnavailable
        try:
            if start_in_recovery:
                raise Live2DUnavailable("Live2D 连续启动失败，请在设置中选择模型后重试")
            self.renderer = create_renderer(window_size=self._window_size, scale=scale,
                                             **self._renderer_options)
        except Live2DUnavailable as exc:
            self.lifecycle, self.recovery_reason = "recovery", str(exc)
            log.warning("Live2D 恢复模式：%s", exc)
        self.animator = self.renderer

        self._food_label = None
        self._setup_food_overlay()

        # 食物库（右键「喂食」子菜单：食物图片贴纸 + 气泡 desc + 状态变化）
        self.food_store = None
        self._food_sticker_cache: dict[tuple, QPixmap] = {}
        self._last_food_ts = 0.0
        # 投喂前金币余额查询回调（控制器注入，返回当前金币）；None 表示不预检
        self.food_money_fn = None
        # 桌宠名字查询回调（控制器注入，右键菜单标题/聊天项实时读取）
        self.pet_name_fn = None
        if foods_path:
            try:
                from app.modules.pet.works import ItemStore
                _fp = Path(foods_path)
                if _fp.is_file():
                    self.food_store = ItemStore.load(_fp)
            except Exception:  # noqa: BLE001
                log.exception("食物库加载失败：%s", foods_path)

        # live2d：头部/眼睛跟随鼠标（驱动物理链，角色才"活"）
        self._look_timer: Optional[QTimer] = None
        self._idle_mask_stopped = False
        # 等模型 ready 再启动跟随和遮罩采样，避免两组延迟回调同时改变视线。
        self._mask_timer = None
        self._mask_sample_epoch = 0

        # 把渲染器的 widget 嵌入到 PetWindow
        self._display_widget = None
        self._mount_display()

        # 气泡 label
        from .reply_bubble import ReplyBubble
        self._bubble_label = ReplyBubble(self)
        self._bubble_label.setStyleSheet(
            "QLabel { background-color: @bubble-bg; color: @bubble-text; "
            "border: 1px solid @bubble-border; "
            "border-radius: 12px; padding: 6px 12px; font-weight: bold; "
            "font-family: 'Microsoft YaHei', sans-serif; font-size: 11px; }")
        self._bubble_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._bubble_shadow = QGraphicsDropShadowEffect(self._bubble_label)
        self._bubble_shadow.setBlurRadius(18)
        self._bubble_shadow.setOffset(0, 3)
        self._bubble_shadow.setColor(self._bubble_shadow_color())
        self._bubble_label.setGraphicsEffect(self._bubble_shadow)
        self._bubble_label.hide()

        # 气泡尖角（小三角，与气泡同色，贴合气泡底部）
        self._bubble_tail = QLabel(self)
        self._bubble_tail.setPixmap(self._make_tail_pixmap())
        self._bubble_tail.hide()

        # 气泡
        self._bubble_text: str = ""
        self._bubble_until: float = 0.0
        self._streaming_bubble: bool = False
        self._bubble_stream_last: float = 0.0
        # 气泡自动隐藏定时器（独立于渲染模式，帧动画 / Live2D 都生效）
        self._bubble_timer = QTimer(self)
        self._bubble_timer.setInterval(250)
        self._bubble_timer.timeout.connect(self._check_bubble_timeout)

        self._status_bar: Optional[QWidget] = None
        self._status_bars: dict[str, QProgressBar] = {}
        self._status_values: dict[str, QLabel] = {}   # 每行末尾的数值标签
        self._attached_state = None
        self._status_visible = False

        # 计数记在 state 上（attach_state 时接上），台词/表情/节流在服务里。
        # 计数记在 state 上（attach_state 时接上），台词/表情/节流在服务里。
        self.poke_service = PetPokeService(cooldown_s=self.PAT_COOLDOWN_S)
        # 控制台也能拍它：HTTP 线程只发信号，Qt 排队回主线程处理
        self._pat_from_console.connect(self._on_pat_click)
        register_poke_handler(self._emit_pat_from_console)

        # 快捷聊天输入框（底部简单输入框）
        self._chat_input: Optional[QLineEdit] = None

        # 拖动
        self._dragging = False
        self._system_moving = False
        self._drag_start = QPoint()

        self._last_user_interaction_ts = 0.0
        self._user_inside = False
        self._shortcut_bar = None
        self._hover_timer = QTimer(self)
        self._hover_timer.setSingleShot(True)
        self._hover_timer.setInterval(550)
        self._hover_timer.timeout.connect(self._show_shortcuts)
        self.mouse_entered.connect(self._queue_shortcuts)
        # 帧计时器

        self._build_window(always_on_top)
        # 默认播放待机
        self._animate("set_idle", )
        # 立即显示第一帧并启动帧计时器

    def _animate(self, method: str, *args) -> None:
        callback = getattr(self.renderer, method, None)
        if callable(callback):
            callback(*args)

    def _mount_display(self) -> None:
        old = self._display_widget
        display = self.renderer.get_widget() if self.renderer else QLabel(self)
        self._display_widget = display
        display.setParent(self)
        display.setGeometry(0, 0, self._window_size.width(), self._window_size.height())
        if self.renderer is None:
            display.setWordWrap(True)
            display.setAlignment(Qt.AlignmentFlag.AlignCenter)
            display.setText(self.recovery_reason + "\n\n右键打开设置，选择模型后重试")
            display.setStyleSheet("background:@surface;color:@text;border-radius:16px;padding:20px;")
            self.clearMask()
        else:
            mounted_renderer = self.renderer
            hooks = getattr(self.renderer, "set_lifecycle_hooks", None)
            if hooks:
                hooks(ready=lambda: self._on_renderer_ready()
                      if self.renderer is mounted_renderer else None,
                      failed=lambda reason: self._on_renderer_failed(reason)
                      if self.renderer is mounted_renderer else None)
            hook = getattr(self.renderer, "set_webengine_hook", None)
            if hook:
                hook(self._install_display_input_filters)
        self._install_display_input_filters(display)
        display.show()
        if old is not None and old is not display:
            old.hide()
            old.deleteLater()

    def _on_renderer_ready(self) -> None:
        self.lifecycle = "ready"
        self.recovery_reason = ""
        for timer in (self._look_timer, self._mask_timer):
            if timer is not None:
                timer.stop()
                timer.deleteLater()
        self._look_timer = self._mask_timer = None
        if self._food_label is not None:
            self._food_label.hide()
            self._food_label.deleteLater()
            self._food_label = None
        self._last_look = None
        self._setup_look_at()
        self._setup_click_mask()
        self._setup_food_overlay()
        self._animate("set_idle")
        restore = getattr(self, "appearance_ready", None)
        if callable(restore):
            restore()
        if not self.isVisible():
            self._animate("pause")
            self._suspend_timers()

    def _on_renderer_failed(self, reason: str) -> None:
        # 等 WebEngine 当前回调退出后再销毁控件。
        renderer = self.renderer
        QTimer.singleShot(0, lambda: self.enter_recovery(reason)
                          if self.renderer is renderer else None)

    def enter_recovery(self, reason: str) -> None:
        self.lifecycle, self.recovery_reason = "recovery", str(reason)
        self._suspend_timers()
        for timer in (self._mask_timer, self._look_timer):
            if timer is not None:
                timer.deleteLater()
        self._mask_timer = self._look_timer = None
        self._mask_sample_epoch += 1
        renderer, self.renderer = self.renderer, None
        self.animator = None
        if renderer is not None:
            self._display_widget = None  # shutdown 持有并销毁旧显示控件。
            renderer.shutdown()
        self._mount_display()

    def retry_live2d(self, model_dir: Path) -> None:
        from app.infra.rendering.renderer_factory import create_renderer, Live2DUnavailable
        if self.renderer is not None:
            self.enter_recovery("正在重新加载 Live2D")
        self._renderer_options["live2d_model_dir"] = Path(model_dir)
        self.lifecycle = "loading"
        try:
            self.renderer = create_renderer(window_size=self._window_size, scale=self._scale,
                                             **self._renderer_options)
            self.animator = self.renderer
            self._mount_display()
        except Live2DUnavailable as exc:
            self.enter_recovery(str(exc))

    def _build_window(self, always_on_top: bool) -> None:
        flags = Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool
        if always_on_top:
            flags |= Qt.WindowType.WindowStaysOnTopHint
        self.setWindowFlags(flags)
        # 保留 WA_TranslucentBackground，配合样式表让 PNG / WebView 透明区可透出桌面
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFixedSize(self._window_size)
        self.setMouseTracking(True)
        self.setAcceptDrops(True)

        # 每个区域带 on_click / on_press 回调，加 sprite 改尺寸不用改业务代码
        self._init_touch_areas()

    def _init_touch_areas(self) -> None:
        """配置触摸热区。"""
        self.touch_areas: list[TouchArea] = [
            TouchArea(
                name=HitZone.HEAD,
                locate=(0.28, 0.06), size=(0.44, 0.36),  # 头部区域
                on_click=self._on_touch_head_click,
                on_press=None, is_press=False,
            ),
            TouchArea(
                name=HitZone.BODY,
                locate=(0.22, 0.42), size=(0.56, 0.30),  # 身体区域
                on_click=self._on_touch_body_click,
                on_press=None, is_press=False,
            ),
            TouchArea(
                name=HitZone.RAISE,
                locate=(0.18, 0.72), size=(0.64, 0.28),  # 整只脚 / 拖动区
                on_click=self._on_touch_raise_click,
                on_press=None, is_press=False,
            ),
        ]

    def _on_touch_head_click(self) -> None:
        """摸头 → 摸头反应（拍一拍只绑双击模型，单击这里只做反应）。"""
        self._animate("play_reaction", 'head')
        self.reaction_requested.emit('head')

    def _on_touch_body_click(self) -> None:
        """身体 → 身体反应。"""
        self._animate("play_reaction", 'body')
        self.reaction_requested.emit('body')

    def _on_touch_raise_click(self) -> None:
        """举起区 → 点脚丫开聊天。"""
        self.chat_requested.emit()

    def _emit_pat_from_console(self, part: str) -> None:
        """控制台触发「拍一拍」：只发信号。

        调用方是 HTTP 线程 —— 这里不能碰控件、不能改状态，
        Qt 会把信号排队到主线程再处理（_on_pat_click）。
        """
        self._pat_from_console.emit(str(part or "head"))

    def _on_pat_click(self, part: str) -> None:
        """一次「拍一拍」：节流 → 表情/动作/台词 → 发出统一事件。

        连点太密就不算一次互动：不发事件、不弹台词、不计数。
        """
        result = self.poke_service.poke(part)
        if not result.get("ok"):
            log.debug("拍一拍被跳过（%s）：%s", result.get("reason"), part)
            return
        self._apply_pat(result)
        self.pat_requested.emit(str(result.get("part") or part))

    def _apply_pat(self, result: dict) -> None:
        """把一次拍一拍演出来：表情 + 动作 + 一句台词（走现有气泡通道）。"""
        part = str(result.get("part") or "")
        try:
            emotion = str(result.get("emotion") or "")
            if emotion:
                self.play_emotion(emotion)
            if part != "model":
                # 「model」= 双击模型：双击自己已经播了动作（转圈圈 / 场景），
                # 别用触摸反应把它打断。
                self._animate("play_reaction", part)
        except Exception:  # noqa: BLE001
            log.exception("拍一拍反应播放失败")
        text = str(result.get("text") or "")
        if text:
            self.show_bubble(text, duration_ms=self.PAT_BUBBLE_MS)

    def _on_chat_input_sent(self) -> None:
        """底部输入框回车发送消息到聊天。"""
        if self._chat_input is None:
            return
        text = self._chat_input.text().strip()
        if text:
            self.chat_input_sent.emit(text)


    def play_reaction(self, where: str) -> None:
        """由外部调用（chat reply / mood trigger）：play reaction。"""
        self._animate("play_reaction", where)

    def play_emotion(self, name: str) -> None:
        self._animate("set_emotion", name)

    def set_idle(self) -> None:
        self._animate("set_idle", )


    def _place_bubble(self) -> None:
        """把气泡 + 尖角一起居中定位在窗口顶部（宽度夹在窗内，不被裁）。"""
        max_width = bubble_max_width(self._window_size.width())
        self._bubble_label.setMaximumWidth(max_width)
        self._bubble_label.setWordWrap(True)
        self._bubble_label.adjustSize()
        bw, bx = bubble_geometry(self._window_size.width(), self._bubble_label.width())
        self._bubble_label.move(bx, 10)
        # 尖角是带 pixmap 的 QLabel：首次显示前 width() 还是 QLabel 默认的 100，
        # 不先 adjustSize 就会按 100 算居中，尖角比气泡中心左偏 41.5px。
        self._bubble_tail.adjustSize()
        tw = self._bubble_tail.width()
        self._bubble_tail.move(bx + (bw - tw) // 2,
                               10 + self._bubble_label.height() - 4)
        self._bubble_tail.show()
        self._apply_overlay_mask()

    def _hide_bubble(self) -> None:
        self._bubble_text = ""
        self._streaming_bubble = False
        self._bubble_label.reset()
        self._bubble_label.hide()
        self._bubble_tail.hide()
        self._apply_overlay_mask()
        self._bubble_timer.stop()   # 气泡已隐藏，停止自动检查定时器

    def _check_bubble_timeout(self) -> None:
        # 周期检查：到期的普通气泡自动隐藏；流式气泡长时间无更新也收尾
        if not self._bubble_text:
            return
        now = time.time()
        if self._streaming_bubble:
            # 60s 没收到新流式内容则强制收尾
            if self._bubble_stream_last and now - self._bubble_stream_last > 60.0:
                self.stop_streaming_bubble()
            return
        if self._bubble_label.pinned or self._bubble_label.underMouse():
            return
        if now >= self._bubble_until:
            self._hide_bubble()

    def show_bubble(self, text: str, duration_ms: int = 4000) -> None:
        if getattr(self, "private_mode", False):
            return
        # 闹钟有自己的独立窗口，其他临时提示过时即丢弃。
        if self._streaming_bubble or self._bubble_label.reply:
            return
        self._bubble_text = text if len(text) <= 60 else text[:57] + "…"
        self._bubble_until = time.time() + duration_ms / 1000.0
        self._bubble_label.setText(self._bubble_text)
        self._bubble_label.show()
        self._place_bubble()
        self._bubble_timer.start()   # 有气泡，启动自动隐藏检查

    def begin_reply(self) -> None:
        if getattr(self, "private_mode", False):
            return
        self._hide_bubble()
        self.show_bubble("…", 60000)
        self._streaming_bubble = True
        self._bubble_stream_last = time.time()

    def reply_status(self, message: str) -> None:
        if self._streaming_bubble and not self._bubble_label.reply:
            self._bubble_text = message
            self._bubble_label.setText(message)
            self._place_bubble()
            self._bubble_stream_last = time.time()

    def show_streaming_bubble(self, text: str) -> None:
        if getattr(self, "private_mode", False) or not text.strip():
            return
        if not self._streaming_bubble:
            self._bubble_label.reset()
        self._streaming_bubble = True
        self._bubble_stream_last = time.time()
        self._bubble_label.update_reply(text)
        if not self._bubble_timer.isActive():
            self._bubble_timer.start()

    def stop_streaming_bubble(self) -> None:
        if not self._streaming_bubble:
            return
        self._streaming_bubble = False
        if not self._bubble_label.reply:
            self._hide_bubble()
            return
        self._bubble_label.render()
        self._bubble_until = time.time() + max(4, min(14, len(self._bubble_text) / 6))

    def _build_status_bar(self) -> None:
        """构建状态栏：4 行，每行文字+进度条+数值，左下角显示。"""
        if self._status_bar is not None:
            return
        self._status_bar = QWidget(self)
        # 面板底色写死 rgba(58,46,110,160) 不是漏改：它在令牌表里唯一命中 overlay，
        # 主题切换时会被换成深色下的 rgba(27,26,25,160) —— 半透明保留、颜色跟主题。
        # 边框与轨道是玻璃高光 / 玻璃槽，两个主题同色才像玻璃，所以保持字面量。
        self._status_bar.setStyleSheet(
            "QWidget { background-color: rgba(58,46,110,160); border: 1px solid "
            "rgba(255,255,255,45); border-radius: 10px; }")
        layout = QVBoxLayout(self._status_bar)
        layout.setContentsMargins(10, 6, 10, 6)
        layout.setSpacing(3)

        bar_style = (
            "QProgressBar {{ background: rgba(255,255,255,26); border: none; "
            "border-radius: 3px; height: 6px; }}"
            "QProgressBar::chunk {{ border-radius: 3px; background: {color}; }}")
        label_style = "color: @veil-text; font-size: 10px; font-family: 'Microsoft YaHei', sans-serif;"
        rows = [
            ("体力", "strength", "@meter-strength"),
            ("饱食", "food",     "@meter-food"),
            ("口渴", "drink",    "@meter-drink"),
            ("心情", "feeling",  "@meter-feeling"),
        ]
        for text, key, color in rows:
            row = QHBoxLayout()
            row.setSpacing(6)
            lbl = QLabel(text)
            lbl.setStyleSheet(label_style)
            lbl.setFixedWidth(48)
            bar = QProgressBar()
            bar.setRange(0, 100)
            bar.setValue(100)
            bar.setFormat("")
            bar.setStyleSheet(bar_style.format(color=color))
            bar.setFixedHeight(6)
            self._status_bars[key] = bar
            # 行末数值：只有色条看不出体力还剩多少
            value = QLabel("0")
            value.setStyleSheet(label_style)
            value.setFixedWidth(34)
            value.setAlignment(
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self._status_values[key] = value
            row.addWidget(lbl)
            row.addWidget(bar, 1)
            row.addWidget(value)
            layout.addLayout(row)

        # 左下角
        self._status_bar.adjustSize()
        self._status_bar.hide()

    def toggle_status_bar(self, visible: bool) -> None:
        """显示/隐藏状态栏。"""
        if self._status_bar is None:
            self._build_status_bar()
        self._status_visible = visible
        if visible:
            # 每次显示时重新定位到左下角（窗口尺寸可能变化）
            self._status_bar.adjustSize()
            bw = self._status_bar.width()
            bh = self._status_bar.height()
            self._status_bar.move(2, self._window_size.height() - bh - 2)
            self._status_bar.show()
            # 显示时补一次刷新：状态栏是懒建的，之前挂着的时候进度条还没更新过，
            # 直接显示会是一排初始值。
            self._refresh_status_bar()
        else:
            self._status_bar.hide()
        self.status_bar_toggled.emit(visible)

    def attach_state(self, state) -> None:
        """挂载 PetState，状态变化自动刷新状态栏。"""
        if self._attached_state is state:
            return
        self._attached_state = state
        # 拍一拍的互动计数记在 state 上（主人拍过它几次 → 它自己记得）
        self.poke_service.state = state
        if state is not None:
            # 在原有 on_change 上叠加刷新 UI，不覆盖其他回调
            original_on_change = getattr(state, 'on_change', None)
            def _combined():
                self._refresh_status_bar()
                if original_on_change is not None:
                    try:
                        original_on_change()
                    except Exception:  # noqa: BLE001
                        pass
            state.on_change = _combined
            self._refresh_status_bar()

    def _refresh_status_bar(self) -> None:
        """刷新数值；表情由 UIController 的统一状态信号驱动。"""
        if self._attached_state is None or not self._status_visible:
            return
        s = self._attached_state
        self._status_bars["strength"].setValue(int(s.strength))
        self._status_bars["food"].setValue(int(s.strength_food))
        self._status_bars["drink"].setValue(int(s.strength_drink))
        self._status_bars["feeling"].setValue(int(s.feeling))
        # 行末数值：只有色条看不出还剩多少
        for key, value in (("strength", int(s.strength)),
                           ("food", int(s.strength_food)),
                           ("drink", int(s.strength_drink)),
                           ("feeling", int(s.feeling))):
            label = self._status_values.get(key)
            if label is not None:
                label.setText(str(value))

    @staticmethod
    def _map_state_to_emotion(q: dict) -> str:
        """状态量化 4 维 → Live2D 表情名。None 表示不切。"""
        mood = q.get("mood", "MID")
        sat = q.get("satiety", "MID")
        favor = q.get("favor", "MID")
        # 三低 → 累垮
        if mood == "LOW" and sat == "LOW" and favor == "LOW":
            return "tired"
        # 单 LOW → 伤心
        if mood == "LOW" or sat == "LOW" or favor == "LOW":
            return "sad"
        # 双好 → 开心
        if mood == "HIGH" and favor == "HIGH":
            return "happy"
        # 心情好 → 开心
        if mood == "HIGH":
            return "happy"
        # 默认走自然
        return "natural"

    def _queue_shortcuts(self):
        if self._shortcut_bar is None or self._shortcut_bar.isHidden():
            self._hover_timer.start()

    def _hide_shortcuts(self):
        self._hover_timer.stop()
        if self._shortcut_bar is not None:
            self._shortcut_bar.hide()
            self._apply_overlay_mask()

    def _show_shortcuts(self):
        if (not self.isVisible() or not self.underMouse() or self._dragging
                or getattr(self, "private_mode", False)
                or (self._chat_input is not None and not self._chat_input.isHidden())):
            return
        if self._shortcut_bar is None:
            from app.core.qt.qt_compat import QToolButton
            self._shortcut_bar = QWidget(self)
            self._shortcut_bar.setStyleSheet(
                "QToolButton { color: @text; background: @card; border: 1px solid @field-border;"
                "border-radius: 6px; font-size: 12px; padding: 0; }"
                "QToolButton:hover { background: @accent-bg; color: @accent-d; }"
                "QToolButton:pressed { background: @accent; color: @bg; }")
            layout = QHBoxLayout(self._shortcut_bar)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(3)
            for title, callback in (("输入", self._toggle_quick_chat_menu), ("说话", None),
                                    ("提醒", self.inbox_requested.emit), ("停止", self.stop_requested.emit)):
                button = QToolButton()
                button.setText(title)
                button.setCursor(Qt.CursorShape.PointingHandCursor)
                button.setFixedSize(40, 27)
                if callback:
                    button.clicked.connect(lambda _checked=False, fn=callback: fn())
                else:
                    button.setToolTip("按住说话，松开发送")
                    button.pressed.connect(self.mic_pressed.emit)
                    button.released.connect(self.mic_released.emit)
                layout.addWidget(button)
        bar = self._shortcut_bar
        bar.adjustSize()
        bar.move(max(0, (self.width() - bar.width()) // 2), self.height() - bar.height() - 3)
        bar.raise_()
        bar.show()
        self._apply_overlay_mask()

    def _build_chat_input(self) -> None:
        """构建底部快捷聊天输入框。"""
        if self._chat_input is not None:
            return
        self._chat_input = QLineEdit(self)
        self._chat_input.setPlaceholderText("直接问我，回车发送")
        self._chat_input.setMaxLength(2000)
        self._chat_input.installEventFilter(self)
        self._chat_input.setStyleSheet(
            "QLineEdit { background-color: @input-bg; color: @text; "
            "border: 1px solid @field-border; border-radius: 4px; "
            "padding: 4px 8px; font-size: 11px; }")
        self._chat_input.textEdited.connect(self.chat_input_edited.emit)
        self._chat_input.returnPressed.connect(self._on_chat_input_sent)
        # 定位到窗口底部
        from app.core.qt.qt_compat import QToolButton
        self._chat_input.setFixedHeight(32)
        self._chat_input.setTextMargins(0, 0, 72, 0)
        self._quick_mic = QToolButton(self._chat_input)
        self._quick_mic.setText("按住说话")
        self._quick_mic.setStyleSheet(
            "QToolButton { color: @accent-d; background: @accent-bg; border: none;"
            "border-radius: 4px; padding: 0; font-size: 12px; }"
            "QToolButton:pressed { background: @accent; color: @bg; }")
        self._quick_mic.setFixedSize(68, 26)
        self._quick_mic.pressed.connect(self.mic_pressed.emit)
        self._quick_mic.released.connect(self.mic_released.emit)
        self._quick_mic.setToolTip("松开后本地识别并发送，不会带上输入框中的草稿")
        self._chat_input.adjustSize()
        self._chat_input.hide()

    def toggle_chat_input(self, visible: bool) -> None:
        """显示/隐藏底部聊天输入框。"""
        if visible and getattr(self, "private_mode", False):
            self.chat_requested.emit()
            return
        if self._chat_input is None:
            if not visible:
                return
            self._build_chat_input()
        if visible:
            self._hide_shortcuts()
            self._chat_input.setFixedWidth(self._window_size.width() - 4)
            self._chat_input.move(2, self._window_size.height() - self._chat_input.height() - 2)
            self._quick_mic.move(self._chat_input.width() - 71, 3)
            self._chat_input.show()
            self._chat_input.raise_()
            self._chat_input.setFocus()
        else:
            self._chat_input.hide()
        self._apply_overlay_mask()

    def set_listening_hint(self, text):
        if not hasattr(self, "_listen_hint"):
            self._listen_hint = QLabel(self)
            self._listen_hint.setStyleSheet(
                "background: @bubble-bg; color: @bubble-text; border-radius: 8px; padding: 4px 8px;")
        hint = self._listen_hint
        if text:
            hint.setText(text)
            hint.adjustSize()
            hint.move(max(0, (self.width() - hint.width()) // 2), max(0, self.height() - hint.height() - 38))
            hint.raise_()
        hint.setVisible(bool(text))
        self._apply_overlay_mask()

    def quick_feedback(self, message):
        from app.core.qt.qt_compat import QToolTip
        if self._chat_input is not None and self._chat_input.isVisible():
            QToolTip.showText(self._chat_input.mapToGlobal(QPoint(0, -28)), message, self._chat_input)
        elif not getattr(self, "private_mode", False) and (self._streaming_bubble or self._bubble_label.reply):
            QToolTip.showText(self.mapToGlobal(QPoint(8, self.height() - 40)), message, self)
        else:
            self.show_bubble(message)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            if self._chat_input is not None and self._chat_input.isVisible():
                self.toggle_chat_input(False)
            else:
                self.stop_requested.emit()
            return
        super().keyPressEvent(event)




    # 但保留一个简单的 paintEvent 用于调试
    def paintEvent(self, evt) -> None:
        # QLabel 会处理精灵绘制，这里什么都不做
        pass


    def _hit_zone(self, pos: QPoint) -> Optional[TouchArea]:
        """把窗口坐标归一化到 sprite 1000x1000，按 priority 找命中的 TouchArea。

        返回 TouchArea 对象（None = 未命中）。优先级：priority 高者胜出。
        """
        if not self.touch_areas:
            return None
        sx = pos.x() / max(1, self.width()) * self.DESIGN_SIZE.width()
        sy = pos.y() / max(1, self.height()) * self.DESIGN_SIZE.height()
        # 按 priority 倒序排，重叠时高 priority 胜出
        sprite_size_tuple = (self.DESIGN_SIZE.width(), self.DESIGN_SIZE.height())
        for area in sorted(self.touch_areas,
                           key=lambda a: -a.priority):
            if area.hit(int(sx), int(sy), sprite_size_tuple):
                return area
        return None

    def mousePressEvent(self, evt: QMouseEvent) -> None:
        self._last_user_interaction_ts = time.time()
        self._drag_animation_started = False  # 重置拖动动画标记
        if evt.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._drag_start = event_global_pos(evt) - self.frameGeometry().topLeft()
            self._press_pos = event_global_pos(evt)  # 保存按下位置用于判断是否拖动
            self.setCursor(QCursor(Qt.CursorShape.ClosedHandCursor))
            # 不接受事件，让 Qt 能正常识别双击
        elif evt.button() == Qt.MouseButton.RightButton:
            self._show_context_menu(event_global_pos(evt))
            evt.accept()

    def mouseMoveEvent(self, evt: QMouseEvent) -> None:
        if self._dragging:
            self._last_user_interaction_ts = time.time()
            # 移动距离 ≥5 像素才算拖动
            if not self._drag_animation_started:
                dist = (event_global_pos(evt) - self._press_pos).manhattanLength()
                if dist >= 5:
                    self._drag_animation_started = True
                    self._animate("start_drag", )
                    # 交给系统拖动窗口：逐事件手动 move() 在带 WebGL 的透明窗口上会一卡一卡
                    handle = self.windowHandle()
                    if handle is not None and hasattr(handle, "startSystemMove"):
                        try:
                            if handle.startSystemMove():
                                self._system_moving = True
                                evt.accept()
                                return
                        except Exception:  # noqa: BLE001
                            pass
            if self._drag_animation_started and not getattr(self, "_system_moving", False):
                # 系统拖动不可用时，越过阈值的这一次移动也要跟上。
                self.move(event_global_pos(evt) - self._drag_start)
            evt.accept()

    def closeEvent(self, evt) -> None:
        """窗口关闭：注销控制台的「拍一拍」回调（别让注册表攥着死对象）。"""
        unregister_poke_handler(self._emit_pat_from_console)
        super().closeEvent(evt)

    def hideEvent(self, evt) -> None:
        """隐藏时暂停 Live2D 动画与常驻计时器，保留模型资源以便快速恢复。"""
        pause = getattr(self.renderer, "pause", None)
        if callable(pause):
            pause()
        self._hide_shortcuts()
        self._suspend_timers()
        super().hideEvent(evt)
        self.visibility_changed.emit(False)

    def showEvent(self, evt) -> None:
        """重新显示时恢复渲染循环 + 常驻定时器。"""
        resume = getattr(self.renderer, "resume", None)
        if callable(resume):
            resume()
        self._resume_timers()
        super().showEvent(evt)
        self.visibility_changed.emit(True)

    def changeEvent(self, evt) -> None:
        """主题切换：重画气泡尖角与阴影。

        尖角是手绘的 QPixmap、阴影是 QGraphicsDropShadowEffect 的颜色，
        两者都不走 QSS —— 主题管理器换不掉，不重画就会留着旧主题的颜色。
        应用换调色板时所有控件都会收到 PaletteChange，这里就是那个钩子。
        """
        super().changeEvent(evt)
        if evt.type() == QEvent.PaletteChange:
            self._refresh_bubble_theme()

    def _bubble_shadow_color(self) -> QColor:
        """气泡阴影色：跟主题的浮层色走（alpha 50，原来的写死紫就是这个意思）。"""
        color = QColor(_token_color("overlay", _OVERLAY_FALLBACK))
        color.setAlpha(50)
        return color

    @staticmethod
    def _make_tail_pixmap() -> QPixmap:
        """画气泡尖角。QPixmap 不走 QSS，只能取当前主题的实色。"""
        tail = QPixmap(18, 12)
        tail.fill(Qt.GlobalColor.transparent)
        painter = QPainter(tail)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(_token_color("bubble-bg", _BUBBLE_BG_FALLBACK)))
        path = QPainterPath()
        path.moveTo(2, 1)
        path.lineTo(16, 1)
        path.lineTo(9, 11)
        path.closeSubpath()
        painter.drawPath(path)
        painter.end()
        return tail

    def _refresh_bubble_theme(self) -> None:
        """按当前主题重画尖角与阴影（QSS 那部分由主题管理器负责）。"""
        tail = getattr(self, "_bubble_tail", None)
        shadow = getattr(self, "_bubble_shadow", None)
        if tail is None or shadow is None:
            return
        shadow.setColor(self._bubble_shadow_color())
        tail.setPixmap(self._make_tail_pixmap())

    def _suspend_timers(self) -> None:
        """隐藏时暂停视线、遮罩、气泡等常驻定时器。"""
        self._mask_sample_epoch += 1
        if self._mask_timer is not None:
            self._mask_timer.stop()
        if self._look_timer is not None:
            self._look_timer.stop()
        self._bubble_timer.stop()

    def _resume_timers(self) -> None:
        """显示时恢复常驻定时器（按隐藏前的状态）。"""
        if self._mask_timer is not None:
            self._idle_mask_stopped = False
            self._mask_timer.start(1500)
            if self._mask_base is None:
                self._schedule_base_mask(800)
        if self._look_timer is not None:
            self._last_look = None
            self._look_timer.start(33)
        if self._bubble_text:
            self._bubble_timer.start()

    def enterEvent(self, evt) -> None:
        """鼠标进入桌宠窗：进入「在看」模式（PR-mute-motion 配合用）。"""
        self._user_inside = True
        self._last_user_interaction_ts = time.time()
        self.mouse_entered.emit()
        super().enterEvent(evt)

    def leaveEvent(self, evt) -> None:
        self._hide_shortcuts()
        self._user_inside = False
        self.mouse_left.emit()
        super().leaveEvent(evt)

    def _install_display_input_filters(self, widget: QWidget) -> None:
        """给显示控件及其所有后代装上事件过滤器（含 QWebEngineView 的 Chromium delegate）。"""
        widget.installEventFilter(self)
        if hasattr(widget, "setAcceptDrops"):
            widget.setAcceptDrops(True)
        for child in widget.findChildren(QWidget):
            child.installEventFilter(self)
            if hasattr(child, "setAcceptDrops"):
                child.setAcceptDrops(True)

    def _is_display_widget(self, obj) -> bool:
        """obj 是否是显示控件（view/label）或其内部后代（Chromium delegate）。

        窗口关闭过程中，事件过滤器还挂在 Qt 控件上、而底层 C++ 对象可能已经被销毁——
        这时 isAncestorOf() 会抛 RuntimeError。PyQt5 在虚拟函数里遇到未捕获异常会直接
        abort 整个进程（crash.log 里那句「wrapped C/C++ object ... has been deleted」之后
        进程就没了），所以这里必须把「对象已经死了」当成「不是显示控件」处理。
        """
        display = getattr(self, "_display_widget", None)
        if display is None or not isinstance(obj, QWidget):
            return False
        try:
            return obj is display or display.isAncestorOf(obj)
        except RuntimeError:  # C++ 对象已销毁（关闭/重渲染中）
            return False

    def eventFilter(self, obj, evt):
        """把显示控件（含 QWebEngineView 内部 delegate）的鼠标/拖拽事件转发给 PetWindow。

        兜一层 RuntimeError：窗口正在销毁时控件可能已经没了，异常冒进 Qt 会让进程直接 abort。
        """
        try:
            if obj is getattr(self, "_chat_input", None) and evt.type() == QEvent.Type.KeyPress:
                if evt.key() == Qt.Key.Key_Escape:
                    if self._quick_mic.isDown():
                        self.stop_requested.emit()
                    self.toggle_chat_input(False)
                    return True
            return self._filter_display_event(obj, evt)
        except RuntimeError:
            return False

    def _filter_display_event(self, obj, evt):
        if not self._is_display_widget(obj):
            return super().eventFilter(obj, evt)

        # 内部 delegate 是页面加载后动态创建的：一旦出现就给它（及其子）补装
        if evt.type() in (QEvent.Type.ChildAdded, QEvent.Type.ChildPolished):
            child = evt.child()
            if isinstance(child, QWidget):
                child.installEventFilter(self)
                for sub in child.findChildren(QWidget):
                    sub.installEventFilter(self)
            return False

        # 鼠标进入/离开：delegate 全屏覆盖，顶层 enterEvent/leaveEvent 收不到
        if evt.type() == QEvent.Type.Enter:
            self._user_inside = True
            self._last_user_interaction_ts = time.time()
            self.mouse_entered.emit()
            return False
        if evt.type() == QEvent.Type.Leave:
            self._user_inside = False
            self.mouse_left.emit()
            return False

        if isinstance(evt, QMouseEvent):
            # 排障用（默认关闭）：PET_DEBUG_INPUT=1 时才把鼠标事件记进日志，
            # 用来判断拖动/右键是「事件没到达」还是「到达了但处理出错」。
            try:
                _now = time.time()
                if os.environ.get("PET_DEBUG_INPUT") == "1" and \
                        _now - getattr(self, "_dbg_input_ts", 0.0) > 20.0:
                    self._dbg_input_ts = _now
                    log.info("[诊断] 鼠标事件到达 PetWindow：type=%s obj=%s pos=%s button=%s "
                             "window=%s display=%s",
                             evt.type(), type(obj).__name__, evt.pos(), evt.button(),
                             (self.width(), self.height()),
                             (self._display_widget.width(), self._display_widget.height()))
            except Exception:  # noqa: BLE001
                pass
            # 注意：必须同时带上全局坐标（否则右键菜单会永远弹在屏幕同一个固定位置）
            local_pt = QPoint(evt.pos())
            global_pt = obj.mapToGlobal(local_pt)
            mapped = QMouseEvent(
                evt.type(),
                self.mapFromGlobal(global_pt),
                global_pt,
                evt.button(),
                evt.buttons(),
                evt.modifiers(),
            )
            if evt.type() == QEvent.Type.MouseButtonPress:
                self.mousePressEvent(mapped)
                return True
            if evt.type() == QEvent.Type.MouseMove:
                self.mouseMoveEvent(mapped)
                return True
            if evt.type() == QEvent.Type.MouseButtonRelease:
                self.mouseReleaseEvent(mapped)
                return True
            if evt.type() == QEvent.Type.MouseButtonDblClick:
                self.mouseDoubleClickEvent(mapped)
                return True
            return False

        # 文件拖拽：delegate/view/PetWindow 坐标完全重合，可直接转发原事件
        if isinstance(evt, QDragEnterEvent):
            self.dragEnterEvent(evt)
            return True
        if isinstance(evt, QDragMoveEvent):
            self.dragMoveEvent(evt)
            return True
        if isinstance(evt, QDragLeaveEvent):
            self.dragLeaveEvent(evt)
            return True
        if isinstance(evt, QDropEvent):
            self.dropEvent(evt)
            return True

        return super().eventFilter(obj, evt)

    def mouseReleaseEvent(self, evt: QMouseEvent) -> None:
        if evt.button() == Qt.MouseButton.LeftButton:
            was_dragging = self._drag_animation_started
            self._dragging = False
            self._drag_animation_started = False
            self._system_moving = False
            self.setCursor(QCursor(Qt.CursorShape.ArrowCursor))
            if was_dragging:
                # 拖动结束，回到待机
                self._animate("end_drag", )
                self.drag_finished.emit()
            else:
                # 没拖动：算一次 click → 走 TouchArea.on_click 回调
                area = self._hit_zone(event_local_pos(evt))
                if area is not None and area.on_click is not None:
                    area.on_click()
            evt.accept()

    def mouseDoubleClickEvent(self, evt: QMouseEvent) -> None:
        # 双击：sprite 播转圈圈；live2d 触发场景配置
        if evt.button() == Qt.MouseButton.LeftButton:
            rtype = self.renderer.get_renderer_type() if self.renderer else "live2d"
            if rtype == "live2d":
                # 双击走「触发场景配置」的 double_click
                self._animate("trigger_scene", 'double_click')
            else:
                self._animate("play_spin", )
            # 双击模型 = 「拍一拍」（owner 定：拍一拍只绑双击）
            self._on_pat_click("model")
            evt.accept()

    _IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp"}

    @classmethod
    def _is_image_url(cls, url) -> bool:
        local = url.toLocalFile() if hasattr(url, "toLocalFile") else ""
        if not local:
            return False
        return Path(local).suffix.lower() in cls._IMAGE_SUFFIXES

    @staticmethod
    def _is_file_url(url) -> bool:
        """判断 URL 是否是本地文件。"""
        local = url.toLocalFile() if hasattr(url, "toLocalFile") else ""
        return bool(local)

    def dragEnterEvent(self, evt: QDragEnterEvent) -> None:
        md = evt.mimeData()
        if (md.hasUrls() and any(self._is_file_url(u) for u in md.urls())) or (md.hasText() and not md.hasUrls()):
            evt.acceptProposedAction()
            self.show_bubble("松开后选择操作" if md.hasUrls() else "松开加入聊天草稿", duration_ms=2000)
        else:
            evt.ignore()

    def dragMoveEvent(self, evt: QDragMoveEvent) -> None:
        if evt.mimeData().hasUrls() or evt.mimeData().hasText():
            evt.acceptProposedAction()
        else:
            evt.ignore()

    def dropEvent(self, evt: QDropEvent) -> None:
        md = evt.mimeData()
        if not md.hasUrls() and md.hasText() and md.text().strip():
            self.composer_requested.emit(md.text()[:2000])
            evt.acceptProposedAction()
            return
        if not md.hasUrls():
            evt.ignore()
            return
        for url in md.urls():
            local = url.toLocalFile()
            if not local:
                continue
            p = Path(local)
            from app.core.qt.qt_compat import QMessageBox
            if p.is_dir():
                confirm = QMessageBox.question(
                    self, "整理文件夹", "仅读取第一层的前 30 个名称，放入待发送的草稿。继续吗？",
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
                if confirm == QMessageBox.Yes:
                    from itertools import islice
                    try:
                        names = [x.name for x in islice(p.iterdir(), 30)]
                    except OSError:
                        self.show_bubble("无法读取这个文件夹。")
                        return
                    self.composer_requested.emit("请仅根据以下名称建议整理方案，不执行文件操作。\n"
                                                 + "\n".join(names)[:1800])
                evt.acceptProposedAction()
                return
            if not p.is_file():
                continue
            if p.suffix.lower() in self._IMAGE_SUFFIXES:
                confirm = QMessageBox.question(
                    self, "图片问答", "复制这张图片到本机聊天附件目录？检查草稿后再发送。",
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
                if confirm == QMessageBox.Yes:
                    self.composer_requested.emit(p)
                evt.acceptProposedAction()
                return

            # 其他文件：弹出操作弹窗（吃掉 / 转换）
            self._on_file_dropped(p)
            evt.acceptProposedAction()
            return
        evt.ignore()

    def _on_file_dropped(self, path: Path) -> None:
        """文件拖入弹窗：吃掉或转换。"""
        from app.ui.widgets.file_dialog import (
            show_file_dialog, send_to_recycle_bin, convert_file,
        )

        try:
            action, convert_suffix = show_file_dialog(path, None)
        except Exception as e:  # noqa: BLE001
            log.error("文件弹窗出错：%s", e)
            self.show_bubble("出错了…", duration_ms=2000)
            return

        if action == "chat":
            self.composer_requested.emit(path)
        elif action == "eat":
            # 吃掉：移到回收站 + 播放 file 动画
            if send_to_recycle_bin(path):
                self._animate("play_file", )
                self.show_bubble(f"吃掉了 {path.name}！", duration_ms=3000)
                self.eat_requested.emit()
                log.info("文件被吃掉（已回收站）：%s", path)
            else:
                self.show_bubble("吃不了这个…", duration_ms=2000)
                ui_style.warn(self, "错误", "无法将文件移到回收站")

        elif action == "convert"and convert_suffix:
            # 转换格式
            dest = convert_file(path, convert_suffix)
            if dest:
                self._animate("play_file", )
                self.show_bubble(f"转换成功：{dest.name}", duration_ms=3000)
                log.info("文件转换成功：%s -> %s", path, dest)
            else:
                self.show_bubble("转换失败了…", duration_ms=2000)
                ui_style.warn(self, "转换失败", f"无法将 {path.name} 转换为 {convert_suffix}")

    def _emit_open_settings(self) -> None:
        self.open_settings_requested.emit()

    def _on_eat_menu(self) -> None:
        """右键菜单「吃饭」：播放吃饭动画 + 通知主程序涨状态。"""
        self._animate("play_eat", )
        self.eat_requested.emit()

    def _on_feed_picked(self, item) -> None:
        """选中食物：播吃/喝动画；冷却内只提示，否则食物图贴纸 + desc 气泡 + 状态变化。"""
        # 吃/喝动画
        try:
            self._animate("play_eat", )
        except Exception:  # noqa: BLE001
            log.exception("喂食动画播放失败")

        # 喂食冷却
        now = time.time()
        if now - self._last_food_ts < self.FEED_COOLDOWN_S:
            left = int(self.FEED_COOLDOWN_S - (now - self._last_food_ts)) + 1
            self.show_bubble(f"刚刚才吃过啦，{left} 秒后再喂我嘛~", duration_ms=2500)
            return
        # 余额不足拦截
        price = float(getattr(item, "price", 0.0) or 0.0)
        money_fn = getattr(self, "food_money_fn", None)
        money = float(money_fn()) if callable(money_fn) else None
        if money is not None and price > 0 and money < price:
            self.show_bubble(
                f"金币不够哦～{item.name}要{price:g}金币，还差{price - money:g}，"
                "去玩小游戏或签到赚金币吧～", duration_ms=4000)
            return
        self._last_food_ts = now

        # 食物图片贴纸
        try:
            img = None
            if self.food_store is not None:
                img = self.food_store.image_path(item)
            if img is not None:
                self.show_food_sticker(str(img))
        except Exception:  # noqa: BLE001
            log.exception("食物图片显示失败")
        # 气泡描述
        text = (getattr(item, "desc", "") or "").strip()
        if not text:
            text = f"谢谢主人的{item.name}~ 好开心！"
        self.show_bubble(text, duration_ms=4000)
        # 通知主程序按食物数值变化状态
        self.food_selected.emit(item.name)


    def _toggle_quick_chat_menu(self) -> None:
        """切换底部快捷输入框显示/隐藏。"""
        self.activateWindow()
        self.toggle_chat_input(self._chat_input is None or self._chat_input.isHidden())

    def _toggle_random_expressions(self) -> None:
        """开关挂机随机表情（保留给程序化调用；菜单项已移入设置面板）。"""
        if self.renderer is None or not hasattr(self.renderer, "set_random_expressions"):
            return
        self.renderer.set_random_expressions(
            not self.renderer.is_random_expressions_enabled())

    def apply_display_size(self, scale: float) -> None:
        """按缩放系数调整窗口与显示控件尺寸（sprite / live2d 通用）。

        live2d 的显示控件是固定尺寸的 QWebEngineView，只改窗口大小没用，
        必须同步调 renderer.set_size 让模型按新画布重新 fit。

        **防抖**：拖滑杆时每一格都会走到这里 → 每次都 resize WebEngine +
        让 Live2D 重新 fit（卡得没法拖）→ 合并成「停手 150ms 后应用一次」。
        """
        scale = float(scale)
        self._scale = scale
        if not self.isVisible():
            # 还没显示（启动时）：立刻应用，别让窗口先闪一下旧尺寸
            self._apply_display_size_now(scale)
            return
        if self._scale_timer is None:
            self._scale_timer = QTimer(self)
            self._scale_timer.setSingleShot(True)
            self._scale_timer.timeout.connect(self._apply_pending_scale)
        self._pending_scale = scale
        self._scale_timer.start(150)

    def _apply_pending_scale(self) -> None:
        """防抖到期：把待应用的缩放真正落地。"""
        pending = getattr(self, "_pending_scale", None)
        if pending is None:
            return
        self._pending_scale = None
        self._apply_display_size_now(pending)

    def _apply_display_size_now(self, scale: float) -> None:
        """真正改尺寸（窗口 + 显示控件 + 渲染器）。"""
        self._scale = float(scale)
        self._window_size = QSize(
            int(self.DESIGN_SIZE.width() * self._scale),
            int(self.DESIGN_SIZE.height() * self._scale),
        )
        self.setFixedSize(self._window_size)
        if self._display_widget is not None:
            self._display_widget.setGeometry(
                0, 0, self._window_size.width(), self._window_size.height())
        resize = getattr(self.renderer, "set_size", None)
        if callable(resize):
            resize(self._window_size.width(), self._window_size.height())
        self._hide_shortcuts()
        if self._chat_input is not None and not self._chat_input.isHidden():
            self.toggle_chat_input(True)
        if self._bubble_label.reply:
            self._bubble_label.render()
            self._place_bubble()
        elif self._bubble_text:
            self._place_bubble()
        # 尺寸变化后旧遮罩坐标失效，需要重建
        self._mask_base = None
        self._body_region = None
        self._mask_prev_region = None
        self._mask_sig = None
        self._mask_stable_count = 0
        # 作废任何正在进行的异步 base 采样
        self._mask_sample_epoch = getattr(self, "_mask_sample_epoch", 0) + 1
        self._base_samples = []
        self._base_poses = []
        if self.isVisible() and self._mask_timer is not None:
            self._schedule_base_mask(800)
        # 闲置时遮罩定时器是停的，尺寸变了没人负责重建 —— 这里主动补一次
        if self.isVisible() and self._mask_timer is not None and not self._mask_timer.isActive():
            self._idle_mask_stopped = False
            self._mask_timer.start(1500)

    # ---------- 缩放入口 ----------
    # 桌宠本体不再做滚轮 / 右键缩放，缩放只能通过设置面板调整。
    # 实际缩放走 apply_display_size + scale_changed 信号 → ui_controller 持久化。

    # 点击穿透遮罩的降采样倍率（1/4 后 numpy 运算量变 1/16）
    MASK_DOWN = 4

    def _setup_click_mask(self) -> None:
        """live2d 模式下周期性从渲染帧的 alpha 通道生成点击穿透遮罩。"""
        if self.renderer is None or self._mask_timer is not None:
            return
        rtype = self.renderer.get_renderer_type()
        if rtype != "live2d":
            return
        self._mask_base = None        # 极限姿势剪影并集（bool 数组）
        self._mask_prev_region: QRegion | None = None
        self._mask_stable_count = 0   # 连续无变化计数：活跃时拉长采样间隔
        self._idle_mask_stopped = False  # JS 闲置时 mask_timer 是否已停
        self._mask_timer = QTimer(self)
        self._mask_timer.timeout.connect(self._update_click_mask)
        # 活跃期间 1.5s 采样，JS 闲置后停止（见 on_renderer_idle）
        self._mask_timer.start(1500)
        # 模型 ready 后（约 2s）采样极限姿势
        self._schedule_base_mask(2000)

    def _schedule_base_mask(self, delay_ms: int) -> None:
        self._mask_sample_epoch += 1
        epoch = self._mask_sample_epoch

        def start():
            if epoch == self._mask_sample_epoch and self.isVisible():
                self._sample_base_mask()

        QTimer.singleShot(delay_ms, start)

    def _grab_opaque(self):
        """抓当前显示帧的 alpha>16 布尔阵列（按 MASK_DOWN 降采样）；失败返回 None。"""
        import numpy as np
        from PyQt5.QtGui import QImage
        w = self._display_widget
        if w is None:
            return None
        img = w.grab().toImage().convertToFormat(QImage.Format_ARGB32)
        h, line = img.height(), img.bytesPerLine() // 4
        # PyQt5 的 constBits() 是无尺寸 sip 指针，需 asstring 显式取字节
        buf = img.constBits().asstring(img.sizeInBytes())
        alpha = np.frombuffer(buf, dtype=np.uint8).reshape(h, line, 4)[:, :, 3]
        return alpha[::self.MASK_DOWN, ::self.MASK_DOWN] > 16

    def _region_from_mask(self, m) -> QRegion:
        """bool 剪影阵列（降采样坐标系）→ QRegion（窗口坐标系）。"""
        import numpy as np
        m = m.copy()
        for _ in range(3):
            m = (m | np.roll(m, 1, 0) | np.roll(m, -1, 0)
                 | np.roll(m, 1, 1) | np.roll(m, -1, 1))
        region = QRegion()
        edges = np.diff(np.pad(m.astype(np.int8), ((0, 0), (1, 1))))
        for y in range(m.shape[0]):
            row = edges[y]
            starts = np.flatnonzero(row == 1)
            ends = np.flatnonzero(row == -1)
            for s, e in zip(starts, ends, strict=False):
                region += QRegion(int(s) * self.MASK_DOWN, y * self.MASK_DOWN,
                                  max(1, int(e - s) * self.MASK_DOWN), self.MASK_DOWN)
        return region

    def _sample_base_mask(self) -> None:
        """采样头转向左右极限（+俯仰）时的剪影并集 → 遮罩下限。"""
        if self.renderer is None or self.renderer.get_renderer_type() != "live2d":
            return
        self._base_poses = [(-0.95, 0.0), (0.95, 0.0),
                            (-0.9, 0.7), (0.9, 0.7), (0.0, 0.0)]
        self._base_samples: list = []
        self._sample_base_step(self._mask_sample_epoch)

    def _sample_base_step(self, epoch: int) -> None:
        if epoch != self._mask_sample_epoch:
            return
        if not getattr(self, "_base_poses", None):
            if self._base_samples:
                acc = self._base_samples[0]
                for s in self._base_samples[1:]:
                    if s.shape != acc.shape:
                        continue  # 尺寸不一致（缩放中途）跳过
                    acc = acc | s
                self._mask_base = acc
                self._update_click_mask()
            self._last_look = None
            self._look_at_cursor()
            return
        dx, dy = self._base_poses.pop(0)
        look = getattr(self.renderer, "look_at", None)
        if callable(look):
            look(dx, dy)

        def grab():
            # 延迟期间若又缩放（epoch 变化），直接终止这轮采样
            if epoch != self._mask_sample_epoch:
                return
            try:
                if self.isVisible() and self.renderer is not None \
                        and getattr(self.renderer, "is_ready", lambda: False)():
                    cur = self._grab_opaque()
                    if cur is not None:
                        if self._base_samples and self._base_samples[0].shape != cur.shape:
                            # 尺寸中途变了，丢弃旧样本，等下一轮重新采样
                            self._base_samples = []
                        self._base_samples.append(cur)
            except Exception:  # noqa: BLE001
                pass
            self._sample_base_step(epoch)

        QTimer.singleShot(450, grab)

    def _apply_overlay_mask(self) -> None:
        # 回复、输入框变大时立即扩展点击范围，不必等待下一次模型截图。
        body = getattr(self, "_body_region", None)
        if body is None:
            return
        region = QRegion(body)
        for child in self.children():
            if (isinstance(child, QWidget) and child is not self._display_widget
                    and not child.isWindow() and not child.isHidden()):
                region += QRegion(child.geometry())
        self.setMask(region)

    def _update_click_mask(self) -> None:
        if not self.isVisible():
            return
        try:
            w = self._display_widget
            if w is None or self.renderer is None \
                    or not getattr(self.renderer, "is_ready", lambda: False)():
                return
            cur = self._grab_opaque()
            if cur is None:
                return
            if not cur.any() and self._mask_base is None:
                # 抓到全透明帧：保留旧遮罩，绝不能 clearMask
                return
            # 当前帧 ∪ 极限姿势下限
            if self._mask_base is not None and self._mask_base.shape != cur.shape:
                # 缩放后旧 base 与新帧尺寸不一致，丢弃旧 base
                self._mask_base = None
            m = cur if self._mask_base is None else (cur | self._mask_base)
            # 签名短路：剪影没实质变化就不重建 QRegion、不调 setMask
            try:
                sig = (int(m.sum()), hash(m[::32, ::32].tobytes()))
            except AttributeError:
                sig = None
            if sig is not None and sig == getattr(self, "_mask_sig", None):
                self._mask_adapt_interval(True)
                return
            self._mask_sig = sig
            self._mask_adapt_interval(False)
            region = self._region_from_mask(m)
            previous = self._mask_prev_region
            self._mask_prev_region = region
            self._body_region = region if previous is None else region.united(previous)
            self._apply_overlay_mask()
        except Exception as _e:  # noqa: BLE001
            # 这里绝不能静默 pass：setMask 之前异常会导致整窗不透明、点不穿
            log.warning("[mask] 点击穿透遮罩更新失败：%s", _e)

    def _mask_adapt_interval(self, stable: bool) -> None:
        """活跃期间：剪影连续无变化时拉长到 3s，一变就恢复 1.5s 跟上动作。"""
        # 定时器还没建好就直接跳过，绝不能抛异常（会中断 _update_click_mask）
        t = self._mask_timer
        if t is None:
            return
        if stable:
            self._mask_stable_count += 1
            if self._mask_stable_count >= 2 and t.interval() != 3000:
                t.start(3000)
        else:
            self._mask_stable_count = 0
            if t.interval() != 1500:
                t.start(1500)

    def on_renderer_idle(self, idle: bool) -> None:
        """静置时减少光标查询，首次移动或恢复动画就回到约 30 Hz。"""
        if self._look_timer is not None and self.isVisible():
            self._look_timer.start(80 if idle else 33)
        if idle:
            # 停之前先做一次采样，确保静置剪影已纳入遮罩
            if self._mask_timer is not None and not self._idle_mask_stopped:
                if self.isVisible():
                    self._mask_sig = None      # 强制重算
                    self._update_click_mask()
                self._idle_mask_stopped = True
                self._mask_timer.stop()
        else:
            if self._mask_timer is not None and self._idle_mask_stopped:
                self._idle_mask_stopped = False
                self._mask_stable_count = 0
                if self.isVisible():
                    self._mask_timer.start(1500)

    def set_always_on_top(self, on: bool) -> None:
        """运行时切换窗口置顶（设置面板「视觉」页）。"""
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, bool(on))
        self.show()   # setWindowFlag 会把可见窗口隐藏，需要重新 show

    def _setup_look_at(self) -> None:
        if self.renderer is None or self._look_timer is not None:
            return
        rtype = self.renderer.get_renderer_type() if self.renderer else "live2d"
        if rtype != "live2d":
            return
        self._look_timer = QTimer(self)
        self._look_timer.timeout.connect(self._look_at_cursor)
        # 移动时约 30Hz，静止时跳过 IPC；5Hz 的阶梯目标会让头部明显顿挫。
        self._look_timer.start(33)

    def _look_at_cursor(self) -> None:
        """把鼠标位置换算成归一化偏移，让模型头部/眼睛看过去。"""
        if not self.isVisible():
            return
        look = getattr(self.renderer, "look_at", None)
        if not callable(look):
            return
        try:
            cur = QCursor.pos()
            center = self.mapToGlobal(
                QPoint(self.width() // 2, self.height() // 2))
            # 灵敏度：1.2 倍窗口距离内从正中偏到边缘
            nx = (cur.x() - center.x()) / max(1.0, self.width() * 1.2)
            ny = (cur.y() - center.y()) / max(1.0, self.height() * 1.2)
            nx = max(-1.0, min(1.0, nx))
            ny = max(-1.0, min(1.0, ny))
            # 鼠标静止时直接短路，省 IPC
            last = getattr(self, "_last_look", None)
            if last is not None and abs(nx - last[0]) < 0.003 and abs(ny - last[1]) < 0.003:
                return
            self._last_look = (nx, ny)
            if self._look_timer is not None and self._look_timer.interval() != 33:
                self._look_timer.start(33)
            look(nx, ny)
        except Exception:  # noqa: BLE001
            pass

    def _setup_food_overlay(self) -> None:
        self._food_label = QLabel(self)
        self._food_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._food_label.setStyleSheet("background:transparent;")
        self._food_label.hide()

    def _present_food_image(self, path: str, *, size: int, rotation: int = 0,
                         duration_ms: int = 4000,
                         cache: Optional[dict] = None) -> bool:
        """把一张图片弹到角色右上角，展示 duration_ms 后消失。

        仅用于喂食图片提示。
        加载成功返回 True；图片不存在 / 无 label 返回 False。
        """
        if self._food_label is None or not path:
            return False
        cache = cache if cache is not None else self._food_sticker_cache
        key = (str(path), int(size), int(rotation))
        pix = cache.get(key)
        if pix is None:
            pix = QPixmap(path)
            if pix.isNull():
                return False
            pix = pix.scaled(
                size, size,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation)
            # 倾斜显示（Qt 屏幕 y 轴向下，正角度 = 视觉顺时针 = 向右倒）
            if rotation:
                pix = pix.transformed(QTransform().rotate(rotation),
                                      Qt.TransformationMode.SmoothTransformation)
            cache[key] = pix

        self._food_label.setPixmap(pix)
        self._food_label.adjustSize()
        # 定位到「模型」右上方：按当前渲染剪影的包围盒（而非窗口角落），
        # 这样放大/缩小桌宠时贴纸始终贴着角色头顶右侧
        right, top = self._model_top_right()
        sw, sh = pix.width(), pix.height()
        x = int(min(max(2, right - sw * 0.55), self.width() - sw - 2))
        y = int(max(2, min(top - sh * 0.45 + 24, self.height() - sh - 2)))
        self._food_label.move(x, y)
        self._food_label.show()
        self._food_label.raise_()
        # 主人反馈：贴纸/食物图片有时候被遮罩挡住, 1.5s 之后才被纳入 mask 区域。
        # _update_click_mask 是 1.5s 一次定时采样, 期间角色 + 贴纸都在动,
        # 贴纸大概率落在旧 mask 外就被裁掉。show 之后立刻单跑一次 mask 更新,
        # 让贴纸矩形(可见子控件)立即进 mask 区域 —— 用户眼里就是"瞬间出现"。
        try:
            QTimer.singleShot(0, self._update_click_mask)
        except Exception:  # noqa: BLE001
            pass
        QTimer.singleShot(max(300, int(duration_ms)), self._food_label.hide)
        return True

    def show_food_sticker(self, path: str, *, duration_ms: int = 4200) -> bool:
        """喂食时把食物图片弹到角色右上角。"""
        if not path:
            return False
        size = max(96, min(180, int(self.width() * 0.42)))
        rotation = 0
        return self._present_food_image(
            path, size=size, rotation=rotation,
            duration_ms=duration_ms, cache=self._food_sticker_cache)

    def _model_top_right(self) -> tuple[int, int]:
        """当前模型剪影的右上角（窗口坐标）；取不到时退化为窗口右上角。"""
        try:
            import numpy as np
            cur = self._grab_opaque()
            if cur is not None and cur.any():
                ys, xs = np.where(cur)
                # cur 是降采样坐标系的，乘回 MASK_DOWN 还原成窗口坐标
                return (int(xs.max()) * self.MASK_DOWN,
                        int(ys.min()) * self.MASK_DOWN)
        except Exception:  # noqa: BLE001
            pass
        return self.width(), 0

    def _pet_name(self) -> str:
        """当前桌宠名字（实时读取配置，改名后右键菜单立即同步）。"""
        fn = getattr(self, "pet_name_fn", None)
        try:
            if callable(fn):
                n = str(fn()).strip()
                if n:
                    return n
        except Exception:  # noqa: BLE001
            pass
        return "桌宠"

    def _show_pet_panel(self, position: QPoint, tab: int | None = None) -> None:
        from app.ui.pet_panel import PetPanel
        panel = getattr(self, "_companion_panel", None)
        if panel is None:
            panel = self._companion_panel = PetPanel(self)
        panel.open_near(position)
        if tab is not None:
            panel.tabs.setCurrentIndex(tab)

    def _show_context_menu(self, global_pos: QPoint) -> None:
        self._show_pet_panel(global_pos)
