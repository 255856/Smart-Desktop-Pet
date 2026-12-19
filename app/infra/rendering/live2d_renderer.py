"""Live2DRenderer：用 QWebEngineView + Cubism Web SDK 渲染 Live2D 模型。"""
from __future__ import annotations

import json
import logging
import mimetypes
import random
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional

from app.infra.rendering.live2d_model_profile import (
    ActionSpec,
    Live2DModelProfile,
    load_model_profile,
)
from app.infra.rendering.live2d_scene import (
    BUILTIN_SCENES,
    CARE_SCENES,
    DEFAULT_TRANSIENT_HOLD_MS,
    SceneBundle,
    SceneStore,
)
from app.infra.rendering.state_motion import INCOMPATIBLE_OUTFITS, MOTION_SCENES, state_motion
from app.infra.rendering.pet_renderer import ModelCapabilities, PetRenderer
from app.core.qt.qt_compat import QObject, QTimer, QUrl, QVBoxLayout, QWidget

# PyQtWebEngine 会在模块加载时初始化 OpenGL plugin，先设置共享上下文
from PyQt5.QtCore import Qt, QCoreApplication, pyqtSlot as Slot
QCoreApplication.setAttribute(Qt.AA_ShareOpenGLContexts, True)

log = logging.getLogger(__name__)

# 资源目录（bridge.html 与本文件同目录；cubism-sdk 在其下）
_HERE = Path(__file__).resolve().parent
_BRIDGE_HTML = _HERE / "live2d_bridge.html"
_SDK_DIR = _HERE / "cubism-sdk"

# 补全 Python 可能缺失的 MIME 映射（影响 QWebEngine 对脚本的解析）
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("application/json", ".json")
mimetypes.add_type("application/octet-stream", ".moc3")
mimetypes.add_type("application/octet-stream", ".vbridger")

try:
    from PyQt5.QtWebEngineWidgets import (
        QWebEngineView, QWebEnginePage, QWebEngineProfile,
    )
    try:
        from PyQt5.QtWebChannel import QWebChannel  # PyQt5 5.15.4+
    except ImportError:
        from PyQt5.QtWebEngineChannel import QWebChannel  # 部分打包版本
    _WEB_ENGINE_AVAILABLE = True
except ImportError as _e:  # pragma: no cover
    log.warning("PyQtWebEngine 未安装：Live2D 不可用，PetWindow 将用 sprite fallback")
    _WEB_ENGINE_AVAILABLE = False
    _WEB_ENGINE_IMPORT_ERROR = _e

# 玩一下/双击等旧接口动作名 → 中文标签（内联动作没有条目名可显示时用）
_LEGACY_ACTION_LABELS = {
    'jump': '起跳', 'stretch': '伸懒腰', 'spin': '转圈圈', 'swim': '游泳',
    'eat': '吃饭', 'file': '吃文件', 'think': '思考', 'tongue': '吐舌头',
    'cheek': '鼓腮帮',
}
# 玩一下菜单默认展示的动作（模型 profile 未声明 quick_play 时）
_DEFAULT_QUICK_PLAY = ['jump', 'eat', 'spin', 'stretch']

# 随机表情一次展示时长（ms）
_RANDOM_HOLD_MS = 4000

#: 桥（QWebChannel）就绪的兜底超时（ms）。
#: 正常路径是 JS 主动通知（onBridgeReady），只有桥不可用时才走兜底。
_BRIDGE_READY_FALLBACK_MS = 5000

#: 静置帧率上限默认值（交互时用 max_fps）。
#: 看不看都是这个场景：静置时减到 12fps，能把“透明窗叠合”的
#: CPU 开销砍掉一半（口型/呼吸/眨眼在 12fps 下仍然顺畅）。
DEFAULT_IDLE_FPS = 12


class _BridgeProxy(QObject):
    """Python 对象暴露给 JS（QWebChannel）。

    JS 端通过 channel.objects.petBridge 访问。
    """

    def __init__(self, renderer: "Live2DRenderer"):
        super().__init__()
        self._renderer = renderer

    @Slot(str)
    def onReady(self, expressions_json: str) -> None:
        self._renderer._on_model_ready(expressions_json)

    @Slot(str)
    def onIllustrations(self, ready: str) -> None:
        self._renderer.illustrations_ready = ready == "1"

    @Slot(str)
    def onError(self, error: str) -> None:
        self._renderer._on_model_error(error)

    @Slot(str)
    def onIdleEnter(self, _payload: str) -> None:
        self._renderer.on_idle_state(True)

    @Slot(str)
    def onIdleExit(self, _payload: str) -> None:
        self._renderer.on_idle_state(False)

    @Slot(str)
    def onActionMask(self, scene: str) -> None:
        view = self._renderer.view
        if view is None or self._renderer._closed:
            return
        window = view.window()
        if getattr(window, "renderer", None) is self._renderer:
            window.set_action_mask(scene)

    @Slot(str)
    def onBridgeReady(self, _payload: str) -> None:
        """JS 侧桥就绪（此刻 loadModel 一定能成功）。"""
        self._renderer.on_bridge_ready()


class _ConsolePage(QWebEnginePage):
    """把 JS console 消息转发到 Python logging。"""

    def javaScriptConsoleMessage(self, level, message, lineNumber, sourceId):
        src = Path(str(sourceId)).name
        # JS 常规 INFO（模型加载进度/Cubism 启动横幅）→ DEBUG；WARN/ERROR 保留
        if level == QWebEnginePage.InfoMessageLevel:
            log.debug("[Live2D JS INFO] %s (%s:%s)", message, src, lineNumber)
        elif level == QWebEnginePage.WarningMessageLevel:
            log.warning("[Live2D JS WARN] %s (%s:%s)", message, src, lineNumber)
        else:
            log.error("[Live2D JS ERROR] %s (%s:%s)", message, src, lineNumber)


def _motion_file(model_dir: Path, motions_cfg: dict, key: str) -> Optional[str]:
    """profile 里声明的动作文件是否存在（存在返回相对路径）。"""
    rel = str(motions_cfg.get(key) or "")
    if rel and (model_dir / rel).is_file():
        return rel
    return None


def _build_settings_payload(model_dir: Path, settings_name: str,
                            profile: Live2DModelProfile) -> bytes:
    """读取 model3.json 并动态注入 Motions / Expressions（原文件不动）。

    很多官方热键包模型（冰糖/超频猫猫）model3.json 极简：表情全靠 VTube
    Studio 热键表驱动、动作文件躺在目录里没注册。注入后官方
    ExpressionManager / MotionManager 直接接管（待机动作自动循环）。
    """
    try:
        settings = json.loads(
            (model_dir / settings_name).read_text(encoding="utf-8"))
    except Exception as e:  # noqa: BLE001
        log.warning("Live2D: 读取 model3.json 失败，跳过注入: %s", e)
        return b""

    fr = settings.setdefault("FileReferences", {})

    expr_defs = profile.expression_defs()
    if expr_defs and not fr.get("Expressions"):
        fr["Expressions"] = expr_defs
        log.info("Live2D: 注入 %d 个表情注册", len(expr_defs))

    if not fr.get("Motions"):
        motions: dict[str, list[dict]] = {}
        idle_file = _motion_file(model_dir, profile.motions_cfg, "idle_file")
        if profile.idle_motion_group and idle_file:
            motions[profile.idle_motion_group] = [{"File": idle_file}]
        sleep_file = _motion_file(model_dir, profile.motions_cfg, "sleep_file")
        if profile.sleep_motion_group and sleep_file:
            motions[profile.sleep_motion_group] = [{"File": sleep_file}]
        # 额外动作组（profile motions.groups）：模型自带的手势/自写动作
        for gname, rel in (profile.motions_cfg.get("groups") or {}).items():
            rel = str(rel or "")
            if rel and (model_dir / rel).is_file():
                motions[str(gname)] = [{"File": rel}]
        if motions:
            fr["Motions"] = motions
            log.info("Live2D: 注入动作组 %s",
                     {k: v[0]["File"] for k, v in motions.items()})

    return json.dumps(settings, ensure_ascii=False).encode("utf-8")


def _make_handler(model_dir: Path, settings_name: str, settings_payload: bytes):
    """生成一个本地 HTTP handler：同时提供 bridge.html / SDK / 模型（同源）。"""
    model_dir = model_dir.resolve()
    sdk_dir = _SDK_DIR.resolve()
    bridge = _BRIDGE_HTML.resolve()
    allowed_roots = [str(model_dir), str(sdk_dir), str(bridge.parent)]
    from app.infra.rendering.texture_cache import display_texture, texture_limit
    limit = texture_limit()
    try:
        settings = json.loads(settings_payload)
        textures = {(model_dir / name).resolve()
                    for name in settings.get("FileReferences", {}).get("Textures", [])}
    except (ValueError, TypeError):
        textures = set()

    def _safe_resolve(base: Path, rel: str) -> Optional[Path]:
        """安全拼接路径，防 ../../ 穿越。"""
        try:
            target = (base / rel).resolve()
        except Exception:  # noqa: BLE001
            return None
        if not any(str(target).startswith(root) for root in allowed_roots):
            return None
        return target

    class _Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _send_file(self, fpath: Path):
            if not fpath.is_file():
                self.send_error(404, f"Not found: {fpath.name}")
                return
            try:
                if fpath.resolve() in textures:
                    try:
                        fpath = display_texture(fpath, limit)
                    except (OSError, ValueError) as error:
                        log.warning("贴图缓存不可用，使用原图 %s：%s", fpath.name, error)
                data = fpath.read_bytes()
            except OSError:
                self.send_error(500)
                return
            ctype = mimetypes.guess_type(str(fpath))[0] or "application/octet-stream"
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(data)

        def _send_bytes(self, data: bytes, ctype: str):
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(data)

        def _route(self, path: str):
            if path in ("/", "/bridge.html"):
                return bridge
            if path == "/chaopin_actions.svg":
                # 只允许模型替换图集，执行脚本始终来自应用目录。
                atlas = (model_dir / "desktop-pet" / "chaopin_actions.svg").resolve()
                if atlas.is_relative_to(model_dir) and atlas.is_file():
                    return atlas
                return bridge.with_name("chaopin_actions.svg")
            if path == "/chaopin_actions.js":
                return bridge.with_name(path[1:])
            if path.startswith("/cubism-sdk/"):
                rel = path[len("/cubism-sdk/"):]
                return _safe_resolve(sdk_dir, rel)
            if path.startswith("/model/"):
                rel = path[len("/model/"):]
                if rel == settings_name:
                    return "__payload__"      # 注入后的 model3.json
                return _safe_resolve(model_dir, rel)
            return None

        def do_GET(self):  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            path = urllib.parse.unquote(parsed.path)

            if path == "/index.json":
                payload = json.dumps({
                    "model_dir": str(model_dir),
                    "settings_json": settings_name,
                }).encode("utf-8")
                self._send_bytes(payload, "application/json; charset=utf-8")
                return

            fpath = self._route(path)
            if fpath == "__payload__":
                if settings_payload:
                    self._send_bytes(settings_payload, "application/json; charset=utf-8")
                else:
                    self.send_error(404, "settings payload unavailable")
                return
            if fpath is None:
                self.send_error(404, f"Unknown path: {path}")
                return
            self._send_file(fpath)

        def do_OPTIONS(self):  # noqa: N802
            self.send_response(204)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
            self.end_headers()

        def log_message(self, fmt, *args):  # noqa: A002
            log.debug("[Live2D HTTP] %s", fmt % args)

    return _Handler


class Live2DRenderer(PetRenderer):
    """PetRenderer 的 Live2D 实现（QWebEngineView + Cubism Web SDK）。"""

    def __init__(self, model_dir: str | Path, widget_size: tuple[int, int] = (800, 800),
                 scale: float = 0.5, hide_watermark: bool = True,
                 random_exp_cfg: Optional[dict] = None,
                 max_fps: int = 30,
                 idle_fps: int = DEFAULT_IDLE_FPS,
                 scene_dir: Optional["Path"] = None):
        if not _WEB_ENGINE_AVAILABLE:
            raise ImportError(
                "Live2DRenderer 需要 PyQtWebEngine。"
                "请 `pip install PyQtWebEngine` 后重试。"
            )
        # WebEngine 的硬约束（顺序）：QApplication 必须先存在。
        # 在事件循环之前实例化 QWebEngineView/QWebEnginePage，Windows 上会直接
        # access violation 抹掉整个进程（crash.log 里 6 次崩溃全在 _ConsolePage
        # 构造处），Python 侧连 except 的机会都没有 —— 所以这里提前拒绝，
        # 让工厂回落 sprite，而不是赌一把。
        if QCoreApplication.instance() is None:
            raise RuntimeError(
                "Live2DRenderer 必须在 QApplication 创建之后构造；"
                "QApplication 未就绪时禁止实例化 WebEngine"
            )

        self.model_dir = Path(model_dir)
        self.illustrations_ready = False
        self.widget_size = widget_size
        self.scale = scale
        self.hide_watermark = hide_watermark
        # 渲染帧率上限（性能）：桌宠待机 30fps 足够顺滑
        self.max_fps = max(5, int(max_fps))
        # 静置（无人看）帧率上限：交互时用 max_fps，静置 4s 后降到它。
        # 不能超过 max_fps（那是用户的硬上限）。
        self._preferred_idle_fps = max(5, int(idle_fps))
        self.idle_fps = min(self._preferred_idle_fps, self.max_fps)
        self._ready = False
        self._paused = False
        self._sleeping = False
        self._thinking = False
        self._talking = False
        self._dragging = False
        self._motion_name = ""
        self._motion_until = 0.0
        self._expressions: list[str] = []
        self._error: Optional[str] = None
        self._page = None
        self._httpd = None
        self._current_emotion: str = "natural"
        self._state_emotion: str = "natural"
        self._state_emotion_pending = False
        self._chat_emotion_active = False
        self._chat_emotion_seq = 0
        # 手动叠加的 toggle 条目（配件/手势/特殊），记录激活项便于再点取消
        self._active_toggles: dict[str, list[str]] = {}   # item 名 -> 参数列表
        self._exclusive_items: dict[str, str] = {}
        self._saved_appearance: dict = {}
        # 思考期间叠加的手势条目（set_idle 恢复时收起）
        self._overlay_items: list[str] = []

        # 找到 model3.json（不硬编码文件名）
        model3 = sorted(self.model_dir.glob("*.model3.json"))
        if not model3:
            raise RuntimeError(f"model_dir 没有 *.model3.json: {self.model_dir}")
        self._settings_name = model3[0].name

        # 模型专属映射配置（每模型一份 *.model.yaml，无 YAML 时自动启发式解析）
        self.profile = load_model_profile(self.model_dir, random_exp_cfg)
        self._settings_payload = _build_settings_payload(
            self.model_dir, self._settings_name, self.profile)

        # 本地同源 HTTP 服务：bridge.html / SDK / 模型都从这里走
        handler = _make_handler(self.model_dir, self._settings_name,
                                self._settings_payload)
        # 静默连接重置：WebView 取消资源加载时 socket 会被强行断开，
        # socketserver 默认把 ConnectionResetError 整段 traceback 打到
        # stderr（纯噪音，静默启动时甚至可能触发写已关闭管道）
        class _QuietHTTPServer(ThreadingHTTPServer):
            def handle_error(self, request, client_address):
                import sys
                exc = sys.exc_info()[1]
                if isinstance(exc, (ConnectionResetError, ConnectionAbortedError,
                                    BrokenPipeError, TimeoutError)):
                    log.debug("[Live2D HTTP] 连接中断 %s: %s", client_address, exc)
                    return
                log.warning("[Live2D HTTP] 请求处理异常 %s: %r",
                            client_address, exc)

        self._httpd = _QuietHTTPServer(("127.0.0.1", 0), handler)
        self._httpd.daemon_threads = True
        self._http_port = self._httpd.server_address[1]
        self._http_base = f"http://127.0.0.1:{self._http_port}"
        self._http_thread = threading.Thread(
            target=self._httpd.serve_forever, name="live2d-http", daemon=True)
        self._http_thread.start()
        log.info("Live2D HTTP server: %s serving %s", self._http_base, self.model_dir)

        # WebView：这里只建一个透明占位容器，真正的 QWebEngineView / QWebEnginePage
        # 延迟到事件循环首帧再实例化（见 _build_webengine）。
        #
        # 为什么必须延迟：crash.log 里 6 次 `Windows fatal exception: access
        # violation` 全部停在 _ConsolePage 的构造处（QWebEnginePage(parent)）。
        # 那时 QApplication.exec() 还没跑，而 MCP / 大脑 / HTTP 线程已经在转了，
        # Chromium 的初始化与这些线程抢同一份状态，直接把进程带走 —— 这种原生
        # 崩溃 Python 侧拦不住，唯一稳的办法是别在那一刻建它。
        self.view = QWidget()
        self.view.setFixedSize(*widget_size)
        self.view.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.view.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.view.setStyleSheet("background: transparent;")
        self._view_layout = QVBoxLayout(self.view)
        self._view_layout.setContentsMargins(0, 0, 0, 0)
        self._view_layout.setSpacing(0)
        # 真正的 WebView（首帧后才有值）；None = 还没建或建失败
        self._webengine_view = None
        self._webengine_built = False
        self._webengine_failed = False
        # 已 shutdown 时首帧回调必须变成空操作（否则关掉之后又建一个 WebEngine）
        self._closed = False
        # 首帧建好 WebView 后要通知上层（PetWindow 靠它补装鼠标/拖拽事件过滤器）。
        # 以前 PetWindow 在构造时递归装一遍就够了；延迟建之后新 view 是后来才出现的，
        # 只在构造时装会漏掉它 —— 表现就是「拖不动、右键没反应」。
        self._webengine_hook = None

        # QWebChannel 桥：纯 QObject，不依赖 WebEngine，可以现在就建
        self._channel = QWebChannel()
        self._proxy = _BridgeProxy(self)
        self._channel.registerObject("petBridge", self._proxy)

        # 从同源 HTTP 加载 bridge（不再用 file://）；页面本身在首帧后创建
        self._load_attempted = False

        # 挂机随机表情定时器（模型 ready 后才真正开始触发）
        self._random_enabled = bool(self.profile.random_enabled)
        self._random_busy = False
        self._random_gesture = ""
        self._random_timer = QTimer()
        self._random_timer.setSingleShot(True)
        self._random_timer.timeout.connect(self._on_random_timeout)

        self._scene_dir = Path(scene_dir) if scene_dir else None
        self.scene_store: Optional[SceneStore] = None
        self._scene_toggles: list[str] = []      # 持续场景叠加的 toggle 条目
        self._transient_toggles: list[str] = []  # 一次性场景临时叠加（到时收起）
        self._persist_sig: Optional[tuple] = None  # 持续场景幂等签名
        self._current_scene: str = ""
        if self._scene_dir is not None:
            self.scene_store = SceneStore.for_model(self._scene_dir, self.model_dir, self.profile)

        # 所有状态就绪后，把 WebEngine 的实例化推迟到事件循环首帧
        # （0ms 单次定时器 = exec() 跑起来后的第一轮事件处理）。
        QTimer.singleShot(0, self._build_webengine)

    def _build_webengine(self) -> None:
        """事件循环首帧：创建 QWebEngineView + 自定义 Page（唯一的崩溃敏感区）。

        整个过程包在 try/except 里收口：创建失败的后果只允许是「这个渲染器降级
        成透明空窗」，绝不允许把整个进程带走 —— Qt 定时器回调里漏出的异常会变成
        abort()，比原来的 access violation 还难查。
        """
        if self._closed or self._webengine_built or self._webengine_failed:
            return
        # 落盘打点：万一这次真的踩崩了，crash.log 里最后一条就是它
        try:
            from app.infra.rendering import renderer_factory as _factory
            _factory._mark_crash_context("live2d:build-webengine")
        except Exception as e:  # noqa: BLE001
            log.debug("崩溃打点失败: %s", e)
        if QCoreApplication.instance() is None:
            self._webengine_failed = True
            self._error = "QApplication 不存在，跳过 WebEngine 创建"
            log.error("Live2D：QApplication 不存在，跳过 WebEngine 创建（降级为空白窗）")
            return
        try:
            view = QWebEngineView()
            view.setFixedSize(*self.widget_size)
            view.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            # WA_TransparentForMouseEvents=False 显式声明（虽然默认值就是 False，但明确写出来更稳）
            # NoContextMenu 策略：不让 WebView 弹自己的右键菜单，让 PetWindow 处理右键操作栏
            view.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)

            # 自定义 Page：透明背景 + console 转发
            page = _ConsolePage(view)
            view.setPage(page)
            # 先挂上引用再调后续 API：任何一步失败时 shutdown() 也能收干净
            self._webengine_view = view
            self._page = page
            self._view_layout.addWidget(view)

            self._tune_webengine()
            from PyQt5.QtGui import QColor
            page.setBackgroundColor(QColor(0, 0, 0, 0))

            # 渲染进程崩溃诊断
            try:
                view.renderProcessTerminated.connect(
                    lambda status, code: self._on_model_error(
                        f"Live2D 渲染进程已停止（{status} / {code}），请在设置中重试"))
            except Exception:  # noqa: BLE001
                pass

            page.setWebChannel(self._channel)
            page.loadFinished.connect(self._on_page_loaded)
            view.setUrl(QUrl(f"{self._http_base}/bridge.html"))
            self._webengine_built = True
            # 通知上层：新 view 出现了，该补装事件过滤器了（拖拽/右键靠它）。
            # 钩子自己的异常不许影响渲染（否则一次装过滤器失败会让整块 Live2D 降级）。
            hook = self._webengine_hook
            if hook is not None:
                try:
                    hook(view)
                except Exception:  # noqa: BLE001
                    log.exception("Live2D：WebEngine 就绪回调失败（不影响渲染）")
            log.info("Live2D WebEngine 已创建（事件循环首帧）: %s", self._http_base)
        except Exception as e:  # noqa: BLE001
            self._webengine_failed = True
            self._error = f"WebEngine 创建失败: {e}"
            self._page = None
            log.exception("Live2D WebEngine 创建失败（进程保留，降级为空白透明窗）: %s", e)
            self._on_model_error(self._error)
            try:
                from app.infra.rendering import renderer_factory as _factory
                _factory._mark_crash_context(
                    f"live2d:build-webengine-failed:{type(e).__name__}")
            except Exception:  # noqa: BLE001
                pass

    def _tune_webengine(self) -> None:
        """关掉这个场景用不到的 Chromium 子系统（省内存 + 少几个后台线程）。

        本项目只用一个本地页面：没有拼写检查、没有插件、没有弹窗、
        没有全屏、不存任何站点数据。开着它们只是白占内存、白跑后台任务。
        """
        try:
            settings = self._page.settings()
        except Exception:  # noqa: BLE001
            return
        for name in ("SpellCheckEnabled", "PluginsEnabled",
                     "JavascriptCanOpenWindows", "FullScreenSupportEnabled",
                     "LocalStorageEnabled", "DnsPrefetchEnabled",
                     "ErrorPageEnabled", "ScreenCaptureEnabled",
                     "LinksIncludedInFocusChain", "AllowRunningInsecureContent"):
            attr = getattr(settings, name, None)
            if attr is None:
                continue    # 版本早没这个开关
            try:
                settings.setAttribute(attr, False)
            except Exception:  # noqa: BLE001
                pass
        try:
            profile = self._page.profile()
            profile.setPersistentCookiesPolicy(
                QWebEngineProfile.NoPersistentCookies)
        except Exception:  # noqa: BLE001
            pass

    def _on_page_loaded(self, ok: bool) -> None:
        """WebView 页面加载完成。

        不再盲等固定的 400ms：JS 侧桥就绪后会主动通知（onBridgeReady），
        那一刻 loadModel 一定能成功（否则 onReady 回调会丢）。
        这 400ms 是启动时的纯浪费（白等一个浏览器进程启动），
        看不看让人等。这里只留一个兜底定时器（桥不可用时也能加载）。
        """
        if not ok or self._load_attempted:
            return
        QTimer.singleShot(_BRIDGE_READY_FALLBACK_MS, self.on_bridge_ready)

    def on_bridge_ready(self) -> None:
        """JS 桥就绪 → 立即 loadModel（不再盲等）。"""
        if self._load_attempted:
            return
        self._load_attempted = True
        self._js_load_model()

    def _js_load_model(self) -> None:
        fit = 0.9  # 模型在画布中的占比（上下留边，避免头顶/脚底贴到窗口边缘）
        # drawable 指纹拦截只对声明了 watermark.mode=drawable 的模型（冰糖）启用；
        # 其它模型（如超频猫猫的水印=Key1 参数开关）走参数层，避免误伤部件。
        hide_wm = "true" if (self.hide_watermark and
                             self.profile.watermark_mode == "drawable") else "false"
        js = (
            f"window.live2d.loadModel("
            f"{json.dumps(self._http_base)}, "
            f"{json.dumps(self._settings_name)}, {fit}, {hide_wm}, "
            f"{int(self.max_fps)}, {int(self.idle_fps)});"
        )
        self._page.runJavaScript(js)
        QTimer.singleShot(10000, self._check_ready_timeout)

    def pause(self) -> None:
        """暂停渲染循环（桌宠隐藏时零 GPU/CPU 开销）。"""
        if getattr(self, "_motion_name", "") in CARE_SCENES:
            self._stop_state_motion()
        self._paused = True
        self._random_timer.stop()
        self._js("window.live2d.pause();")

    def resume(self) -> None:
        """恢复渲染循环（桌宠重新显示）。"""
        self._paused = False
        self._js("window.live2d.resume();")
        if self._ready and self._random_enabled and not self._random_timer.isActive():
            self._arm_random_timer()

    def on_idle_state(self, idle: bool) -> None:
        """JS 闲置/活跃状态切换：通知 pet_window 停/启遮罩采样（静置时零 grab）。"""
        win = self.view.window() if self.view else None
        cb = getattr(win, "on_renderer_idle", None)
        if callable(cb):
            cb(idle)

    def _check_ready_timeout(self) -> None:
        if not self._ready and not self._error:
            self._on_model_error("Live2D 模型加载超时，请检查模型资源后重试")

    def _on_model_ready(self, expressions_json: str) -> None:
        # 走到这里 = WebEngine 这一路真的跑通了 → 通知入口清掉「启动崩溃守卫」
        try:
            from app.infra.rendering.renderer_factory import notify_live2d_healthy
            notify_live2d_healthy()
        except Exception as e:  # noqa: BLE001
            log.debug("清理启动崩溃守卫失败: %s", e)
        self._ready = True
        hook = getattr(self, "_ready_hook", None)
        if hook:
            QTimer.singleShot(0, hook)
        try:
            self._expressions = json.loads(expressions_json)
        except Exception:  # noqa: BLE001
            self._expressions = []
        # 同步一次画布尺寸（防止页面加载时 view 尚未布局导致 fit 到错误尺寸）
        w, h = self.widget_size
        self._js(f"window.live2d.resize({w}, {h});")
        # 跟踪参数（模型自己的头/身输入参数，如 AngleX/AngleY/AngleZ）：
        # 必须在模型 ready 后下发，之后鼠标跟随才写对参数。
        if self.profile.tracking_params:
            self._js("window.live2d.setTrackParams("
                     f"{json.dumps(self.profile.tracking_params)}, "
                     f"{json.dumps(self.profile.tracking_eyes)});")
        log.info("Live2D 模型加载成功: %d 个表情", len(self._expressions))

        # 水印处理（按 profile 模式）：
        # * drawable：loadModel(hideWm=true) 已在桥端按指纹拦截图层（冰糖）
        # * part：把水印部件透明度置 0（超频猫猫 Part14 星雾语企划水印）
        # * param：保证水印开关参数处于安全值
        if self.hide_watermark:
            if self.profile.watermark_mode == "part" and self.profile.watermark_part_ids:
                self._js("window.live2d.hideParts("
                         f"{json.dumps(self.profile.watermark_part_ids)}, 0);")
            elif self.profile.watermark_mode == "param" \
                    and self.profile.watermark_param:
                self._apply_params([], {self.profile.watermark_param:
                                        self.profile.watermark_safe_value})
        # 隐藏装饰部件（如超频猫猫 Part10 粉色翅膀/星星背景框）
        if self.profile.hide_parts:
            self._js("window.live2d.hideParts("
                     f"{json.dumps(self.profile.hide_parts)}, 0);")

        # 启动挂机随机表情心跳
        if self._random_enabled:
            self._arm_random_timer()
        # 等桥就绪再应用初始场景，否则构造时的待机命令会丢失。
        self.restore_appearance(self._saved_appearance)
        try:
            if not self.trigger_scene("startup"):
                self.set_idle()
        except Exception:  # noqa: BLE001
            log.exception("开机场景应用失败")

    def set_lifecycle_hooks(self, *, ready=None, failed=None) -> None:
        self._ready_hook, self._failure_hook = ready, failed
        if self._error and failed:
            QTimer.singleShot(0, lambda: failed(self._error))

    def _on_model_error(self, error: str) -> None:
        self._ready = False
        self._error = error
        log.error("Live2D 模型加载失败: %s", error)
        hook = getattr(self, "_failure_hook", None)
        if hook:
            hook(error)

    def _js(self, code: str) -> None:
        """通过 WebView 执行 JS。

        统一加 ``window.live2d`` 守卫：PetWindow 构造时会立即调 set_idle，
        此刻页面/桥脚本可能还没加载完（window.live2d 为 undefined），
        不加守卫会在 console 抛 TypeError。
        """
        if self._page is not None:
            self._page.runJavaScript(f"if(window.live2d){{{code}}}")

    def is_ready(self) -> bool:
        return self._ready

    def _apply_params(self, reset_ids: list[str], param_map: dict[str, float]) -> None:
        """直接写一组 core 参数（先复位 reset_ids，再设置 param_map），持久、不被表情切换撤销。"""
        js = (
            f"window.live2d.applyParams({json.dumps(reset_ids)}, "
            f"{json.dumps(param_map)});"
        )
        self._js(js)

    def _play_item_expr(self, item, hold_ms: Optional[int] = None,
                        fade_in: float = 0.3, fade_out: float = 0.4) -> None:
        """把一个分类条目作为表情播放（ExpressionManager，切表情自动替换）。"""
        params = [{"Id": pid, "Value": val, "Blend": "Add"}
                  for pid, val in item.params.items()]
        if not params:
            return
        self._play_custom_expr(f"__item_{item.name}", params, hold_ms=hold_ms,
                               fade_in=fade_in, fade_out=fade_out)

    def _play_custom_expr(self, slot: str, params: list[dict],
                          hold_ms: Optional[int] = None,
                          fade_in: float = 0.12, fade_out: float = 0.3) -> None:
        """播放自定义表情（模型支持但没注册成 exp3 文件的参数）。

        slot 是唯一槽位名（同名只注册一次并复用）；params 为
        [{Id, Value, Blend}]。hold_ms 不为 None 时，到时自动恢复当前情绪；
        为 None 时持续显示，由 set_idle / _restore_emotion 恢复。
        """
        js = (
            f"window.live2d.playCustomExpression("
            f"{json.dumps(slot)}, {json.dumps(params)}, {fade_in}, {fade_out});"
        )
        self._js(js)
        if hold_ms is not None:
            QTimer.singleShot(int(hold_ms), self._restore_emotion_if_awake)

    def _restore_emotion_if_awake(self) -> None:
        """一次性表情结束后恢复前台状态；睡眠不打断，思考不提前结束。"""
        if self._sleeping:
            return
        if self._thinking:
            self.set_thinking()
        else:
            self._restore_emotion()

    def _restore_emotion(self) -> None:
        """恢复当前选定的情绪（一次性动作 / 思考 / 触摸反应结束后调用）。"""
        if self._current_emotion and self._current_emotion != "natural":
            cat = self.profile.emotion_category()
            item = cat.item(self._current_emotion) if cat else None
            if item is not None:
                self._play_item_expr(item)
                return
            if self._current_emotion in self._expressions:
                self._js(f"window.live2d.setExpression({json.dumps(self._current_emotion)});")
                return
        self._js("window.live2d.resetExpressionState();")

    def _resolve_emotion(self, name: str) -> Optional[str]:
        """解析通用名 / 模型名；自然返回 natural，未绑定返回 None。"""
        return self.profile.resolve_emotion(name)

    def _arm_random_timer(self) -> None:
        if getattr(self, "_paused", False):
            return
        lo = max(1, self.profile.random_min_s)
        delay = random.randint(lo, max(lo, self.profile.random_max_s)) * 1000
        self._random_timer.start(delay)

    def _on_random_timeout(self) -> None:
        if self._random_enabled and self._ready and not getattr(self, "_paused", False):
            if not self.is_expression_busy() and not self._random_busy and not self._motion_active():
                if self.trigger_scene("random"):
                    self._arm_random_timer()
                    return
                pool = self.profile.random_pool_items()
                if pool:
                    name = random.choice(pool)
                    # 避免和上一次相同（不重样才显得"在变"）
                    if name == getattr(self, "_last_random", None) and len(pool) > 1:
                        name = random.choice([p for p in pool if p != name])
                    self._last_random = name
                    item = self.profile.find_item(name)
                    if item is not None:
                        cat = self.profile.category(item.category)
                        log.debug("Live2D 随机播放: %s", name)
                        if cat is not None and cat.emotion:
                            # 表情：展示几秒后恢复当前情绪
                            self._random_busy = True
                            self._play_item_expr(item, hold_ms=_RANDOM_HOLD_MS)
                            QTimer.singleShot(
                                _RANDOM_HOLD_MS + 500,
                                lambda: setattr(self, "_random_busy", False))
                        else:
                            # 手势/动作：持久生效（保持到下次随机/手动切换）
                            self.activate_menu_item(item.category, item.name,
                                                    toggle_off=False)
                            if item.category == "gesture":
                                self._random_gesture = item.name
                            # 概率叠加一个随机表情（姿势+表情同时变化，更生动）
                            faces = [n for n in pool
                                     if (it := self.profile.find_item(n)) is not None
                                     and (c := self.profile.category(it.category))
                                     is not None and c.emotion]
                            if faces and random.random() < 0.5:
                                face = self.profile.find_item(random.choice(faces))
                                if face is not None:
                                    self._play_item_expr(
                                        face, hold_ms=_RANDOM_HOLD_MS + 1500)
            self._arm_random_timer()

    def note_activity(self) -> None:
        """外部交互（触摸/拖拽/聊天）后重置随机表情计时（有互动就不挂机）。"""
        if self._random_enabled and self._random_timer.isActive():
            self._arm_random_timer()

    def set_random_expressions(self, enabled: bool) -> None:
        """开关挂机随机表情（右键菜单 / 设置页）。"""
        self._random_enabled = bool(enabled)
        if enabled:
            self._arm_random_timer()
        else:
            self._random_timer.stop()

    def set_random_interval(self, min_s: int, max_s: int) -> None:
        """调整挂机随机的触发间隔（秒），立即重新计时。"""
        self.profile.random_min_s = max(5, int(min_s))
        self.profile.random_max_s = max(self.profile.random_min_s, int(max_s))
        self.note_activity()

    def set_max_fps(self, fps: int) -> None:
        """运行时调整渲染帧率上限。"""
        self.max_fps = max(5, int(fps))
        # 上限只约束当前帧率，调高后恢复设置页里原有的待机偏好。
        self.idle_fps = min(self._preferred_idle_fps, self.max_fps)
        self._js(f"if(window.live2d){{window.live2d.setMaxFps({self.max_fps});"
                 f"window.live2d.setIdleFps({self.idle_fps});}}")

    def set_idle_fps(self, fps: int) -> None:
        """运行时调整**静置**（无人看）帧率上限。

        只影响静置一段（无交互 4s 以后）的帧率；交互时仍然是 max_fps。
        不能超过 max_fps（用户的硬上限）。
        """
        self._preferred_idle_fps = max(5, int(fps))
        self.idle_fps = min(self._preferred_idle_fps, self.max_fps)
        self._js(f"if(window.live2d){{window.live2d.setIdleFps({self.idle_fps});}}")

    def is_random_expressions_enabled(self) -> bool:
        return self._random_enabled

    # 单个临时图层在帧末自动释放。Python 只记录占用期，不用延时回调改回旧的表情。
    def _motion_active(self):
        return bool(self._motion_name) and time.monotonic() < self._motion_until

    def _stop_state_motion(self):
        if self._motion_name:
            self._motion_name = ""
            self._motion_until = 0.0
            self._js("window.live2d.stopStateMotion();")

    def end_idle_scene(self):
        if self._motion_name == "idle_lonely":
            self._stop_state_motion()

    def illustration_configs(self):
        """给每个场景提供同一组动作选项，标记默认动作与当前装扮的冲突。"""
        from app.infra.rendering.state_motion import ILLUSTRATIONS, conflicts
        if self.profile.name != "超频猫猫" or not self.scene_store:
            return []
        manual = self._active_toggles.keys() - {getattr(self, "_random_gesture", "")}
        manual_conflict = bool(conflicts(self.profile, manual))
        return [{"id": scene, "name": name, "ready": self.illustrations_ready,
                 "covered": manual_conflict or bool(conflicts(self.profile, self.get_scene_bundle(scene).toggles))}
                for scene, name in ILLUSTRATIONS.items()]

    def preview_illustration(self, scene):
        if not self.illustrations_ready or not self._ready or self._closed or self._paused:
            return "桌宠动作还未就绪，请先显示桌宠"
        if self._sleeping or self._thinking or self._dragging:
            return "请在桌宠醒来、回复完成或拖动结束后预览"
        if scene not in MOTION_SCENES or self.profile.name != "超频猫猫" or not self.scene_store:
            return "当前模型没有这个动作"
        bundle = self.get_scene_bundle(scene)
        if not state_motion(self.profile, scene, bundle)["illustrated"]:
            bundle = self.scene_store.default_bundle(scene) or SceneBundle()
        manual = self._active_toggles.keys() - {getattr(self, "_random_gesture", "")}
        if not state_motion(self.profile, scene, bundle, active_items=manual)["illustrated"]:
            return "请先解除手动手势或不兼容的装扮，再预览动作"
        self.preview_bundle(bundle, scene_id=scene)
        return ""

    def _play_state_motion(self, scene, bundle, *, hold_ms=None, preview=False):
        # 挂机随机抽到的手势可以被暂时盖住，否则第一次随机后新动作就无法再出现。
        manual = set(self._active_toggles)
        if not bundle.motion:
            manual.discard(getattr(self, "_random_gesture", ""))
        motion = state_motion(self.profile, scene, bundle, hold_ms=hold_ms, preview=preview,
                              active_items=manual)
        if not motion["params"] and not motion["curves"]:
            return False
        self._motion_name = scene
        self._motion_until = (float("inf") if motion["persistent"]
                              else time.monotonic() + motion["duration"] / 1000)
        self._js(f"window.live2d.playStateMotion({json.dumps(motion)});")
        return True

    def _care_action(self, scene, bundle, hold_ms):
        # 主动交互可以接替养成提示，背景提示不抢用户正在看的表演。
        if (not self._ready or self._closed or getattr(self, "_paused", False)
                or self._sleeping or self._dragging or self._talking
                or (self._thinking and scene != "fed") or self._current_scene.startswith("game_")):
            return False
        if scene not in ("voice_wake", "fed"):
            if self._chat_emotion_active or self._transient_toggles or self._random_busy:
                return False
            if self._motion_active() and self._motion_name in ("voice_wake", "fed", "idle_lonely"):
                return False
        return self._play_state_motion(scene, bundle, hold_ms=hold_ms)

    def set_idle(self) -> None:
        """待机：头身姿态回正、临时姿态参数复位，并恢复当前情绪（发型保持）。

        走路/拖拽/一次性动作会留下角度偏移，回待机时平滑回正；
        表情类临时效果（吃饭/思考等）通过 ExpressionManager 切回当前情绪恢复；
        用户主动选择的情绪与发型不会被覆盖。
        """
        if self._sleeping:
            return
        if self._motion_name in ("thinking", "dragging"):
            self._stop_state_motion()
        self._thinking = False
        for p in self.profile.pose_angle_params:
            self._js(f"window.live2d.setParam({json.dumps(p)}, 0.0, 400);")
        # 模型用自己的跟踪参数时，姿态偏移也要回正（否则拖拽歪头会一直挂着）
        if self.profile.tracking_params:
            self._js("window.live2d.setPose(0, 0, 0);")
        # 收起思考等叠加的手势条目
        if self._overlay_items:
            overlay, self._overlay_items = self._overlay_items, []
            for name in overlay:
                item = self.profile.find_item(name)
                if item is not None:
                    self._apply_params(list(item.params.keys()), {})
        if self._state_emotion_pending and not self._chat_emotion_active:
            self._current_emotion = self._resolve_emotion(self._state_emotion) or "natural"
            self._state_emotion_pending = False
        self._restore_emotion()
        if (self._ready and self.scene_store and not self._dragging and not self._talking and not self._chat_emotion_active
                and not self._motion_active() and not self._current_scene.startswith("game_")):
            idle = self.scene_store.effective_bundle("idle")
            if idle and not idle.is_empty():
                self.trigger_scene("idle")

    def _idle_if_awake(self) -> None:
        """一次性动作结束后回待机（睡觉中不打断）。"""
        if not self._sleeping and not self._thinking:
            self.set_idle()

    def is_sleeping(self) -> bool:
        """主程序按这个状态选择清醒或睡眠时的体力变化速率。"""
        return self._sleeping

    def set_sleep(self) -> None:
        if self._sleeping or not self._ready:
            return
        self._stop_state_motion()
        if self._talking:
            self.set_talking(False)
        if self._thinking:
            self.set_idle()
            self._stop_state_motion()
        self._clear_toggle_items(self._transient_toggles)
        self._transient_toggles.clear()
        if self._chat_emotion_active:
            self._cancel_chat_emotion()
            self._current_emotion = self._resolve_emotion(self._state_emotion) or "natural"
        self._sleeping = True
        b = self.scene_store.effective_bundle("sleeping") if self.scene_store else None
        # 猫猫的待机动作没有眼睑轨道，直接切换 Zzz 会将闭眼值留在动作基线中。
        # 睡眠改用帧末叠加，清除后下一帧就能自然睁眼。
        if self.profile.name == "超频猫猫":
            self._play_state_motion("sleeping", b or SceneBundle())
            return
        # 回正头身（角度参数仍可用 setParam 平滑）
        for p in self.profile.pose_angle_params:
            self._js(f"window.live2d.setParam({json.dumps(p)}, 0.0, 400);")
        # 模型自带睡眠开关参数（如超频猫猫 Param216/218）
        if self.profile.sleep_params:
            self._apply_params([], self.profile.sleep_params)
        # 内联睡眠表情（冰糖闭眼合嘴）
        if self.profile.sleep_expr_params:
            self._play_custom_expr("__pet_sleep", self.profile.sleep_expr_params,
                                   hold_ms=None, fade_in=0.4, fade_out=0.3)
        # 睡眠动作（Zzz）：先停掉待机动作，避免动作每帧覆写睡眠参数
        if self.profile.sleep_motion_group:
            self._js("window.live2d.stopMotions();")
            self._js(f"window.live2d.playMotion("
                     f"{json.dumps(self.profile.sleep_motion_group)});")
        # 场景配置：睡觉额外外观（toggles 进 overlay，醒来收起；表情临时显示不改当前情绪）
        if b is not None and not b.is_empty():
            for name in b.toggles:
                if self._is_toggle_item(name) and name not in self._overlay_items:
                    it = self.profile.find_item(name)
                    self._overlay_items.append(name)
                    self._apply_params([], it.params)
            if b.emotion:
                item = self.profile.find_item(b.emotion)
                if item is not None:
                    self._play_item_expr(item)

    def set_wake(self) -> None:
        if not self._sleeping:
            return
        layered = self._motion_name == "sleeping"
        self._stop_state_motion()
        self._sleeping = False
        if not layered and self.profile.sleep_motion_group:
            self._js("window.live2d.stopMotions();")
        if not layered and self.profile.wake_params:
            self._apply_params([], self.profile.wake_params)
        # 待机动作通常由 MotionManager 自动恢复，这里显式补一刀更稳
        if not layered and self.profile.idle_motion_group:
            self._js(f"window.live2d.playMotion("
                     f"{json.dumps(self.profile.idle_motion_group)});")
        # set_idle 会把 ExpressionManager 切回当前情绪（自然睁眼），角度回正
        self.set_idle()
        # 醒来场景外观（用户配置时才生效）
        try:
            self.trigger_scene("wake")
        except Exception:  # noqa: BLE001
            log.exception("醒来场景应用失败")

    def set_thinking(self) -> None:
        """AI 思考中：持续思考表情 + 可选叠加手势（回复后 set_idle 恢复）。"""
        if self._sleeping:
            return
        if self._thinking and self._motion_name == "thinking":
            return
        self._stop_state_motion()
        self._thinking = True
        # 用户在「触发场景配置」里覆盖的 AI 思考组合优先
        b = self.scene_store.effective_bundle("thinking") if self.scene_store else None
        if b is not None and b.is_empty():
            return
        if b and self.profile.name == "超频猫猫":
            self._play_state_motion("thinking", b)
            return
        if b is not None and not b.is_empty():
            if b.emotion:
                item = self.profile.find_item(b.emotion)
                if item is not None:
                    self._play_item_expr(item)
            for name in b.toggles:
                if self._is_toggle_item(name) and name not in self._overlay_items:
                    it = self.profile.find_item(name)
                    self._overlay_items.append(name)
                    self._apply_params([], it.params)
            return
        # 模型默认（YAML triggers.thinking）
        if self.profile.thinking_expr:
            item = self.profile.find_item(self.profile.thinking_expr)
            if item is not None:
                self._play_item_expr(item)
        elif self.profile.thinking_params:
            self._play_custom_expr("__pet_think", self.profile.thinking_params,
                                   hold_ms=None)
        for name in self.profile.thinking_items:
            item = self.profile.find_item(name)
            if item is not None and name not in self._overlay_items:
                self._overlay_items.append(name)
                self._apply_params([], item.params)

    def play_reaction(self, where: str) -> None:
        """触摸反应：短暂表情/微笑 + 歪头，随后回到当前情绪。"""
        if self._sleeping or self._thinking:
            return
        self._stop_state_motion()
        self.note_activity()
        tilt = 0.3 if where == 'head' else 0.15
        scene_id = "touch_head" if where == "head" else "touch_body"
        hold = int(self.profile.touch_hold_ms or 700)
        b = self.scene_store.effective_bundle(scene_id) if self.scene_store else None
        if b is not None and self.scene_store.is_overridden(scene_id):
            if not b.is_empty():
                self.trigger_scene(scene_id)
            return
        if b is not None and not b.is_empty():
            # 用户配置的触摸组合（表情 + 手势）
            hold = int(b.hold_ms or hold)
            if b.emotion:
                item = self.profile.find_item(b.emotion)
                if item is not None:
                    self._play_item_expr(item, hold_ms=hold)
            added = self._add_toggle_items(b.toggles)
            self._transient_toggles.extend(added)
            QTimer.singleShot(hold + 250, lambda: self._end_transient(added))
        elif self.profile.touch_expr:
            item = self.profile.find_item(self.profile.touch_expr)
            if item is not None:
                self._play_item_expr(item, hold_ms=hold)
        elif self.profile.touch_params:
            self._play_custom_expr("__pet_touch", self.profile.touch_params,
                                   hold_ms=hold)
        if self.profile.tracking_params:
            # 模型用自己的跟踪参数（AngleX/AngleY）：走桥端姿态偏移
            self._js("window.live2d.setPose(0.30, 0.0, "
                     f"{int(hold)});")
        else:
            self._js(f"window.live2d.setParam('ParamAngleX', {tilt}, 150);")
        QTimer.singleShot(hold, self._restore_emotion_if_awake)

    def has_animation(self, key: str) -> bool:
        """同名工具动作与聊天情绪分流，包含用户另存的模型动作。"""
        return key in self.profile.actions or bool(self.scene_store and self.scene_store.custom_by_hook(key))

    def play_animation(self, anim_name: str) -> None:
        """一次性动作：用户自定义（绑定工具动作键）优先，否则按 profile.actions。"""
        if self._sleeping:
            return
        self.note_activity()
        key = str(anim_name).lower()
        if self.scene_store is not None:
            custom = self.scene_store.custom_by_hook(key)
            if custom is not None:
                self._play_custom_bundle(custom)
                return
            if key == "eat" and self.scene_store.effective_bundle("fed") is not None:
                self.trigger_scene("fed")
                return
        spec = self.profile.actions.get(key)
        if spec is None:
            log.warning("Live2D: 未知动作 '%s'（模型 %s 未配置）",
                        anim_name, self.profile.name)
            return
        self._run_action_spec(spec, slot=f"__pet_{key}")

    def _run_action_spec(self, spec: ActionSpec, slot: str) -> None:
        dur = int(spec.duration_ms or 800)
        if spec.kind == "item":
            item = self.profile.find_item(spec.item)
            if item is None:
                log.warning("Live2D: 动作引用的条目不存在: %s", spec.item)
                return
            # 持久生效：动作/表情保持到下一次切换（聊天情绪/触发规则自动换、
            # 或菜单手动换），而不是播一下就还原成呆立。待机动作在其下继续循环。
            self.activate_menu_item(item.category, item.name, toggle_off=False)
            return
        if spec.kind == "expr":
            self._play_custom_expr(slot, spec.params, hold_ms=dur + 250)
            return
        if spec.kind == "pose_anim":
            # 点头 / 摇头：桥端叠加在跟踪值上的姿态动画（不与模型 motion 抢参数）
            self._js("window.live2d.playPoseAnim("
                     f"{json.dumps(spec.pose_anim)}, {int(spec.duration_ms)});")
            QTimer.singleShot(spec.duration_ms + 200, self._idle_if_awake)
            return
        if spec.kind == "motion":
            # 模型自带动作组（如「挥手」「抚胸」）：model3.json 里注入过的组名
            self._js("window.live2d.playMotion("
                     f"{json.dumps(spec.motion_group)});")
            back = spec.return_motion_group
            if back:
                delay = spec.return_after_ms or (spec.duration_ms + 300)
                QTimer.singleShot(delay, lambda: self._js(
                    "window.live2d.playMotion("
                    f"{json.dumps(back)});"))
            QTimer.singleShot(spec.duration_ms + 300, self._idle_if_awake)
            return
        # 姿态类：setParam 平滑插值，结束回待机（角度回正）
        if spec.param:
            self._js(
                f"window.live2d.setParam({json.dumps(spec.param)}, "
                f"{spec.value}, {dur});"
            )
        QTimer.singleShot(dur + 300, self._idle_if_awake)

    def play_eat(self) -> None:
        # 实际投喂使用养成场景；工具单独表演 eat 时直接使用该工具的绑定。
        if self._sleeping or self._talking or self._dragging:
            return
        if self.scene_store and self.scene_store.is_overridden("fed"):
            self.trigger_scene("fed")
            return
        self.play_animation("eat")

    def play_file(self) -> None:
        self.play_animation('file')

    def play_spin(self) -> None:
        self.play_animation('spin')

    def play_stretch(self) -> None:
        self.play_animation('stretch')

    def play_jump(self) -> None:
        self.play_animation('jump')

    def play_swim(self) -> None:
        self.play_animation('swim')

    def start_drag(self) -> None:
        self._dragging = True
        if self._sleeping or self._thinking:
            return
        self._stop_state_motion()
        self.note_activity()
        b = self.scene_store.effective_bundle("dragging") if self.scene_store else None
        if b is not None:
            if not b.is_empty():
                self._play_state_motion("dragging", b)
            return
        if self.profile.tracking_params:
            self._js("window.live2d.setPose(0.35, -0.20, 0);")
        else:
            self._js("window.live2d.setParam('ParamAngleX', 0.5, 200);")
            self._js("window.live2d.setParam('ParamAngleY', -0.3, 200);")

    def end_drag(self) -> None:
        self._dragging = False
        if not self._thinking:
            self.set_idle()

    def _movement(self, scene: str, direction: str) -> None:
        if self.is_expression_busy() or self._current_scene.startswith("game_"):
            return
        if self.trigger_scene(scene):
            return
        if scene == "edge_hide":
            self.set_idle()
            return
        if self.profile.tracking_params:
            # 模型用自己的跟踪参数：整体朝移动方向偏一点
            v = 0.45 if direction == 'left' else -0.45
            self._js(f"window.live2d.setPose(0.0, {v}, 0);")
            return
        if direction == 'left':
            self._js("window.live2d.setParam('ParamAngleY', 1.0, 300);")
        elif direction == 'right':
            self._js("window.live2d.setParam('ParamAngleY', -1.0, 300);")

    def set_walk(self, direction: str) -> None:
        self._movement("walk", direction)

    def set_crawl(self, direction: str) -> None:
        self._movement("crawl", direction)

    def set_edge_hide(self, direction: str) -> None:
        self._movement("edge_hide", direction)

    def set_parameter(self, name: str, value: float, duration_ms: int = 0) -> None:
        self._js(
            f"window.live2d.setParam({json.dumps(name)}, {value}, {duration_ms});"
        )

    def look_at(self, dx: float, dy: float) -> None:
        """头部/眼睛看向某个方向（dx/dy ∈ [-1,1]，相对画面中心的归一化偏移）。

        持续调用（如鼠标跟踪定时器）会驱动物理链（头发/手臂摆动），
        是 Live2D 角色"生动"的主要输入。
        """
        dx = max(-1.0, min(1.0, float(dx)))
        dy = max(-1.0, min(1.0, float(dy)))
        self._js(f"window.live2d.focus({dx:.3f}, {dy:.3f});")

    def set_talking(self, on: bool) -> None:
        """口型同步：说话期间开合嘴巴（profile.lipsync_param 驱动）。"""
        on = bool(on) and not self._sleeping
        if self._talking == on:
            return
        self._talking = on
        if on and not (self._thinking or self._dragging or self._motion_name.startswith("chat_")):
            # 开始朗读不能切掉同时触发的签到、游戏结算或工具动作。
            background = ("idle", "idle_lonely", "random", "late_night", "low_energy", "hungry", "cheerful")
            if not self._motion_active() or self._motion_name in background:
                self._stop_state_motion()
                self.trigger_scene("talking")
        elif not on and self._motion_name == "talking":
            self._stop_state_motion()
        if on:
            param = getattr(self.profile, "lipsync_param", "ParamMouthOpenY") \
                or "ParamMouthOpenY"
            self._js(f"window.live2d.startTalk({json.dumps(param)});")
        else:
            self._js("window.live2d.stopTalk();")

    def set_expression(self, name: str) -> None:
        """兼容旧接口：已知表情走条目外观，未知名字交给 ExpressionManager。"""
        key = self._resolve_emotion(name)
        if key:
            self.set_emotion(key)
        else:
            self._js(f"window.live2d.setExpression({json.dumps(name)});")

    def set_webengine_hook(self, fn) -> None:
        """注册「首帧 WebView 建好」回调：收到新 view，用它补装事件过滤器。

        PetWindow 拖拽/右键依赖装在这个 view 上的 eventFilter；延迟创建后
        构造期那次递归安装覆盖不到它，所以必须在这里补一次。
        """
        self._webengine_hook = fn

    def get_widget(self):
        return self.view

    def set_size(self, w: int, h: int) -> None:
        """调整渲染区尺寸（设置面板改角色大小时），模型按新画布重新 fit。"""
        self.widget_size = (int(w), int(h))
        if self.view is not None:
            self.view.setFixedSize(*self.widget_size)
        if self._webengine_view is not None:
            self._webengine_view.setFixedSize(*self.widget_size)
        # 页面未 ready 时只记尺寸，_on_model_ready 会按 widget_size resize
        self._js(f"window.live2d.resize({int(w)}, {int(h)});")

    def shutdown(self) -> None:
        self._closed = True
        self._random_timer.stop()
        self._js("window.live2d.shutdown();")
        if getattr(self, "_httpd", None) is not None:
            try:
                self._httpd.shutdown()
                self._httpd.server_close()
                self._http_thread.join(timeout=2)
            except Exception:  # noqa: BLE001
                log.exception("关闭 Live2D HTTP server 失败")
            self._httpd = None
        # 真正的 WebView 可能还没建（首帧前就退出）或建失败，两种情况都要收干净
        if self._webengine_view is not None:
            try:
                self._webengine_view.stop()
                self._webengine_view.deleteLater()
            except Exception as e:  # noqa: BLE001
                log.debug("回收 WebEngine view 失败: %s", e)
            self._webengine_view = None
        self._page = None
        if self.view is not None:
            self.view.deleteLater()
            self.view = None

    def supports_expression_listing(self) -> bool:
        return True

    def list_expressions(self) -> list[str]:
        return list(self._expressions)

    def get_emotion_options(self) -> list[tuple[str, str]]:
        """情绪菜单：自然表情 + 模型情绪组条目。"""
        options = self.profile.emotion_options()
        if len(options) <= 1:
            return super().get_emotion_options()
        return options

    def set_state_emotion(self, name: str) -> None:
        """养成状态作为背景表情；聊天展示、思考和睡眠期间仅更新背景。"""
        if name == self._state_emotion:
            return
        self._state_emotion = name
        if not (self._chat_emotion_active or self._thinking or self._sleeping):
            self._set_emotion(name)
        else:
            self._state_emotion_pending = True

    def is_expression_busy(self) -> bool:
        return (self._chat_emotion_active or self._thinking or self._sleeping or self._talking
                or self._dragging or (self._motion_active() and self._motion_name != "idle_lonely"))

    def _cancel_chat_emotion(self) -> None:
        """手动选择或其他持续场景取得控制权后，旧回复计时器不再恢复背景。"""
        self._chat_emotion_seq += 1
        self._chat_emotion_active = False
        if self._motion_name.startswith("chat_"):
            self._stop_state_motion()
        if self._current_scene.startswith("chat_"):
            self._clear_toggle_items(self._scene_toggles)
            self._scene_toggles = []
            self._current_scene = ""
            self._persist_sig = None

    def set_chat_emotion(self, name: str, hold_ms: int = 8000) -> bool:
        """回复表情至少展示一个短时段，再恢复最新背景；旧计时器不覆盖新回复。"""
        if self._sleeping:
            return False
        self._stop_state_motion()
        from app.infra.rendering.live2d_scene import CHAT_EMOTION_SCENES
        key = str(getattr(name, "value", name)).lower()
        scene_id = CHAT_EMOTION_SCENES.get(key)
        bundle = self.scene_store.effective_bundle(scene_id) if self.scene_store and scene_id else None
        if bundle is not None and bundle.is_empty():
            return True  # 显式禁用：保持当前外观，也不安排恢复。
        self._persist_sig = None  # 同一情绪的新回复也要覆盖思考临时表情。
        applied = self.trigger_scene(scene_id) if scene_id else False
        if not applied:
            applied = self._set_emotion(key)
        if not applied:
            return False
        self._chat_emotion_active = True
        self._chat_emotion_seq += 1
        seq = self._chat_emotion_seq
        QTimer.singleShot(max(1000, hold_ms), lambda: self._finish_chat_emotion(seq))
        log.debug("Live2D 回复表情：%s → %s（场景 %s）", key, self._current_emotion, scene_id)
        return True

    def _finish_chat_emotion(self, seq: int) -> None:
        if self._closed or not self._chat_emotion_active or seq != self._chat_emotion_seq:
            return
        self._chat_emotion_active = False
        if self._motion_name.startswith("chat_"):
            self._stop_state_motion()
        if self._current_scene.startswith("chat_"):
            self._clear_toggle_items(self._scene_toggles)
            self._scene_toggles = []
            self._current_scene = ""
            self._persist_sig = None
        # 正在思考或睡眠时只更新恢复目标，不覆盖正在播放的临时表达。
        target = self._resolve_emotion(self._state_emotion) or "natural"
        self._current_emotion = target
        self._state_emotion_pending = False
        if not (self._thinking or self._sleeping):
            self._restore_emotion()

    def set_emotion(self, name: str) -> bool:
        if not self._sleeping:
            self._stop_state_motion()
        self._cancel_chat_emotion()
        self._state_emotion_pending = False
        return self._set_emotion(name)

    def _set_emotion(self, name: str) -> bool:
        """切换情绪（走 ExpressionManager，与发型独立共存）；'natural' 恢复自然。"""
        self.note_activity()
        if name in (None, "", "natural", "default", "none"):
            self._reset_emotion()
            return True
        key = self._resolve_emotion(name)
        if key == "natural":
            self._reset_emotion()
            return True
        item = self.profile.find_item(key) if key else None
        if item is not None:
            self._current_emotion = item.name
            self._play_item_expr(item)
            return True
        else:
            # 兜底：模型注册了但 profile 没覆盖的名字，直接交给 ExpressionManager
            if name in self._expressions:
                self._current_emotion = name
                self._js(f"window.live2d.setExpression({json.dumps(name)});")
                return True
            log.warning("Live2D 模型 %s 未绑定表情：%s", self.profile.name, name)
            return False

    def reset_emotion(self) -> None:
        self._cancel_chat_emotion()
        self._state_emotion_pending = False
        self._reset_emotion()

    def _reset_emotion(self) -> None:
        """恢复自然表情（ExpressionManager 回到空表情），发型保持不变。"""
        self._current_emotion = "natural"
        self._js("window.live2d.resetExpressionState();")

    def get_menu_groups(self) -> list[dict]:
        """Live2D 分类子菜单数据：五大类条目（菜单据此动态生成）。

        返回 [{"id","label","mode","items":[(item_id,label)]}, ...]；
        sprite 渲染器返回空列表（PetRenderer 默认实现），菜单不渲染这部分。
        """
        groups: list[dict] = []
        for cat in self.profile.categories:
            items: list[tuple[str, str]] = []
            if cat.hairstyle:
                items.append(("__default__", "默认发型"))
            items.extend((it.name, it.label) for it in cat.items)
            if items:
                kind = ("emotion" if cat.emotion else
                        "hairstyle" if cat.hairstyle else
                        "action" if cat.play else "category")
                groups.append({"id": cat.id, "label": cat.label, "kind": kind,
                               "mode": cat.mode, "items": items})
        return groups

    def capabilities(self) -> ModelCapabilities:
        """模型支持的外观、表情与动作能力。"""
        return self.profile.capabilities()

    def activate_menu_item(self, group_id: str, item_id: str,
                           toggle_off: bool = True) -> None:
        """菜单/设置页点击一个分类条目。

        toggle_off=False 时若条目已激活则保持激活（动作播放路径用：
        「保持到下次切换」而不是再点一下取消）。
        """
        cat = self.profile.category(group_id)
        if cat is None:
            return
        if group_id == "gesture":
            self._random_gesture = ""
        if not self._sleeping:
            self._stop_state_motion()
        elif group_id == "gesture" or item_id in INCOMPATIBLE_OUTFITS:
            # 休息时允许用户换装，只收起画出的双臂，继续闭眼呼吸。
            self._js("window.live2d.stopIllustration();")
        self.note_activity()
        if cat.play:
            # 动作分类：点了就播一下（不改变外观激活状态）
            self.play_animation(item_id)
            return
        if item_id == "__default__":
            # 组复位：情绪组回自然表情（走 ExpressionManager），其余整组参数归零（发型默认）
            if cat.emotion:
                self.reset_emotion()
            else:
                self._apply_params(cat.params(), {})
                self._exclusive_items.pop(group_id, None)
            return
        item = cat.item(item_id)
        if item is None:
            return
        if cat.emotion:
            self.set_emotion(item_id)      # 情绪条目：持久并参与恢复
            return
        if cat.mode == "exclusive":
            self._apply_params(cat.params(), item.params)
            self._exclusive_items[group_id] = item_id
            return
        # toggle 组：再点一次取消（toggle_off=False 时保持）
        if item_id in self._active_toggles and toggle_off:
            self._apply_params(self._active_toggles.pop(item_id), {})
        else:
            if not toggle_off:
                # 动作播放路径：同分类只保留最新一个手势（避免叠加出奇怪姿势）
                for name in [n for n in self._active_toggles
                             if n != item_id and cat.item(n) is not None]:
                    self._apply_params(self._active_toggles.pop(name), {})
            self._active_toggles[item_id] = list(item.params.keys())
            self._apply_params([], item.params)

    def reset_all_appearance(self) -> None:
        """复位全部外观：所有分类参数归零 + 表情回自然（相当于 VTS 的 F6）。"""
        if not self._sleeping:
            self._stop_state_motion()
        self._cancel_chat_emotion()
        self._state_emotion_pending = False
        self._active_toggles.clear()
        self._exclusive_items.clear()
        self._overlay_items.clear()
        self._current_emotion = "natural"
        self._apply_params(self.profile.all_item_params(), {})
        if self.hide_watermark:
            if self.profile.watermark_mode == "part" and self.profile.watermark_part_ids:
                self._js("window.live2d.hideParts("
                         f"{json.dumps(self.profile.watermark_part_ids)}, 0);")
            elif self.profile.watermark_mode == "param" \
                    and self.profile.watermark_param:
                self._apply_params([], {self.profile.watermark_param:
                                        self.profile.watermark_safe_value})
        self._js("window.live2d.resetExpressionState();")

    def get_active_items(self) -> set:
        """当前激活的分类条目名集合（供设置面板 chip 初始化选中态）。

        包含 toggle 组（配件/手势/特殊）叠加项和当前情绪；互斥组的
        当前选择（含默认项）通过 get_appearance_selection 单独返回。
        """
        active = set(self._active_toggles.keys())
        if self._current_emotion and self._current_emotion != "natural":
            active.add(self._current_emotion)
        return active

    def get_appearance_selection(self) -> dict:
        """装扮选中态，不包含临时情绪、动作与思考叠加。"""
        return {cat.id: self._exclusive_items.get(cat.id, "__default__")
                for cat in self.profile.categories
                if not cat.emotion and not cat.play and cat.mode == "exclusive"}

    def export_appearance(self) -> dict:
        temporary = set(self._overlay_items) | set(self._transient_toggles) | set(self._scene_toggles)
        return {cat.id: ([self._exclusive_items[cat.id]] if cat.id in self._exclusive_items else [])
                if cat.mode == "exclusive" else [it.name for it in cat.items
                    if it.name in self._active_toggles and it.name not in temporary]
                for cat in self.profile.categories if not cat.emotion and not cat.play}

    def restore_appearance(self, selection: dict) -> None:
        # 首帧未到时仅记住选择；模型加载与开机场景之后再应用。
        self._saved_appearance = selection if isinstance(selection, dict) else {}
        if not self._ready:
            return
        for cat in self.profile.categories:
            if cat.emotion or cat.play or cat.id not in self._saved_appearance:
                continue
            items = self._saved_appearance[cat.id]
            if not isinstance(items, list):
                continue
            self._apply_params(cat.params(), {})
            self._exclusive_items.pop(cat.id, None)
            for item in cat.items:
                self._active_toggles.pop(item.name, None)
            valid = [name for name in items if isinstance(name, str) and cat.item(name)]
            for name in valid[:1] if cat.mode == "exclusive" else valid:
                self.activate_menu_item(cat.id, name, toggle_off=False)

    #  触发场景动作（设置面板「触发场景配置」可视化驱动）
    # 一次性场景集合（播放后恢复当前持续外观）
    _TRANSIENT_SCENES = {sid for sid, _, kind, _ in BUILTIN_SCENES
                         if kind == "transient"}
    _SCENE_DEFAULT_HOLD = {
        "touch_head": 700, "touch_body": 700,
        "double_click": 1600, "reminder": 2500,
    }

    def _is_toggle_item(self, name: str) -> bool:
        """条目名是否属于配件/手势/特殊（toggle 叠加组）。"""
        item = self.profile.find_item(name)
        if item is None:
            return False
        cat = self.profile.category(item.category)
        return cat is not None and not cat.emotion and not cat.hairstyle

    def _add_toggle_items(self, names: list) -> list:
        """叠加 toggle 条目，返回真正生效的条目名（已激活的不重复）。"""
        added = []
        for n in names:
            if not n or n in self._active_toggles or not self._is_toggle_item(n):
                continue
            item = self.profile.find_item(n)
            self._active_toggles[n] = list(item.params.keys())
            self._apply_params([], item.params)
            added.append(n)
        return added

    def _clear_toggle_items(self, names: list) -> None:
        """收起指定 toggle 条目（复位参数并从激活表移除）。"""
        for n in list(names):
            if n in self._active_toggles:
                self._apply_params(self._active_toggles.pop(n), {})

    def _play_persistent_bundle(self, b: SceneBundle, scene_id: str = "") -> None:
        """持续场景：替换式应用（表情/发型持久，toggle 场景替换）。"""
        sig = (b.motion, b.emotion, b.hairstyle, tuple(sorted(b.toggles)))
        if sig == self._persist_sig and scene_id == self._current_scene:
            return
        self._clear_toggle_items(self._scene_toggles)
        self._scene_toggles = []
        if b.emotion:
            self._set_emotion(b.emotion)
        if b.hairstyle:
            self.set_hairstyle(b.hairstyle)
        self._scene_toggles = self._add_toggle_items(b.toggles)
        self._persist_sig = sig
        self._current_scene = scene_id

    def _play_transient_bundle(self, b: SceneBundle, hold_ms: int) -> None:
        """一次性场景：临时表情 + 临时 toggles，到时恢复当前持续外观。"""
        hold = max(400, int(hold_ms or DEFAULT_TRANSIENT_HOLD_MS))
        if b.emotion:
            item = self.profile.find_item(b.emotion)
            if item is not None:
                self._play_item_expr(item, hold_ms=hold)
        added = self._add_toggle_items(b.toggles)
        self._transient_toggles.extend(added)
        QTimer.singleShot(hold + 250, lambda: self._end_transient(added))

    def _end_transient(self, added: list) -> None:
        """一次性动作结束：收起本次临时 toggles，恢复当前情绪。"""
        for n in list(added):
            if n in self._transient_toggles:
                self._transient_toggles.remove(n)
        if not self._sleeping:
            self._clear_toggle_items(added)
            self._restore_emotion_if_awake()

    def trigger_scene(self, scene_id: str, hold_ms: Optional[int] = None) -> bool:
        """外部触发一个固定场景（情绪 / 开机 / 提醒 / 闲置 / 深夜等）。

        无配置（用户未覆盖且模型默认也没有）时直接返回，不改变外观。
        """
        if self.scene_store is None:
            return False
        b = self.scene_store.effective_bundle(scene_id)
        if b is None:
            return False
        if b.is_empty():
            return True  # 用户显式留空表示此场景不改外观。
        if b.motion == "none" and not (b.emotion or b.hairstyle or b.toggles):
            return True
        if scene_id in CARE_SCENES or scene_id == "idle_lonely":
            return self._care_action(scene_id, b, hold_ms)
        if self._sleeping:
            return False
        if scene_id == self._motion_name and self._motion_active() and scene_id == self._current_scene:
            return True
        if scene_id != "late_night" and not self._thinking:
            self._stop_state_motion()
        if scene_id not in self._TRANSIENT_SCENES and not scene_id.startswith("chat_"):
            self._cancel_chat_emotion()
        if scene_id in self._TRANSIENT_SCENES:
            hold = hold_ms or b.hold_ms or self._SCENE_DEFAULT_HOLD.get(scene_id, DEFAULT_TRANSIENT_HOLD_MS)
            if not self._thinking and (b.motion in MOTION_SCENES or b.hairstyle or b.emotion == "natural"):
                if self._play_state_motion(scene_id, b, hold_ms=hold):
                    return True
            self._play_transient_bundle(b, hold)
        else:
            self._play_persistent_bundle(b, scene_id)
            if b.motion in MOTION_SCENES and (not self._thinking or scene_id.startswith("chat_")):
                self._play_state_motion(scene_id, b, hold_ms=hold_ms)
        return True

    def restore_scene_appearance(self) -> None:
        """退出环境场景（闲置/深夜）后恢复自然外观：收起场景叠加、表情回自然。

        发型保留（用户可能手动选了发型），只清场景带来的 toggle 与情绪。
        """
        if self._motion_name == self._current_scene and self._current_scene.startswith(("game_", "late_night")):
            self._stop_state_motion()
        if self.is_expression_busy():
            return
        self._clear_toggle_items(self._scene_toggles)
        self._scene_toggles = []
        self._persist_sig = None
        self._current_scene = ""
        if not self._sleeping:
            self.reset_emotion()

    def preview_bundle(self, b: SceneBundle, hold_ms: int = 2600, *, scene_id="") -> None:
        """设置面板「试穿」：临时应用组合，约 2.6 秒后恢复当前情绪。"""
        if self._sleeping or self._thinking:
            return
        self.note_activity()
        self._stop_state_motion()
        # 预览只使用临时图层，避免把试穿的发型写成用户的常驻选择。
        if not self._play_state_motion(scene_id or "preview", b, hold_ms=hold_ms, preview=True):
            self._play_transient_bundle(b, hold_ms)

    def get_scene_bundle(self, scene_id: str) -> SceneBundle:
        if self.scene_store is None:
            return SceneBundle()
        return self.scene_store.bundle_for_preview(scene_id)

    def set_scene_bundle(self, scene_id: str, b: SceneBundle) -> None:
        if self.scene_store is not None:
            self.scene_store.set_bundle(scene_id, b)
            self._refresh_bound_scene(scene_id)

    def reset_scene_bundle(self, scene_id: str) -> None:
        if self.scene_store is not None:
            self.scene_store.reset_scene(scene_id)
            self._refresh_bound_scene(scene_id)

    def _refresh_bound_scene(self, scene_id):
        if self._motion_name == scene_id:
            self._stop_state_motion()
        was_current = self._current_scene == scene_id
        if was_current:
            self._persist_sig = None
            self._clear_toggle_items(self._scene_toggles)
            self._scene_toggles = []
            self._current_scene = ""
            self._current_emotion = self._resolve_emotion(self._state_emotion) or "natural"
            self._restore_emotion()
        if scene_id == "sleeping" and self._sleeping and self.profile.name == "超频猫猫":
            self._play_state_motion(scene_id, self.get_scene_bundle(scene_id))
        elif scene_id == "thinking" and self._thinking:
            self.set_thinking()
        elif scene_id == "dragging" and self._dragging:
            self.start_drag()
        elif was_current and not self.is_expression_busy():
            self.trigger_scene(scene_id)

    def scene_is_overridden(self, scene_id: str) -> bool:
        return bool(self.scene_store and self.scene_store.is_overridden(scene_id))

    def get_custom_actions(self) -> list:
        return list(self.scene_store.custom_actions) if self.scene_store else []

    def add_custom_action(self, name, hook, b: SceneBundle, hold_ms: int) -> dict:
        return self.scene_store.add_custom_action(name, hook, b, hold_ms)

    def update_custom_action(self, cid, **kw) -> None:
        self.scene_store.update_custom_action(cid, **kw)

    def remove_custom_action(self, cid) -> bool:
        return self.scene_store.remove_custom_action(cid)

    def play_custom_action(self, cid: str) -> None:
        """右键菜单 / 设置面板播放一个自定义动作（一次性后恢复）。"""
        if self.scene_store is None:
            return
        a = self.scene_store.custom_by_id(cid)
        if not a:
            return
        self._play_custom_bundle(a)

    def _play_custom_bundle(self, action: dict) -> None:
        if self._sleeping or self._dragging:
            return
        b = SceneStore.action_bundle(action)
        if b.is_empty() or (b.motion == "none" and not (b.emotion or b.toggles or b.hairstyle)):
            return
        self.note_activity()
        self._stop_state_motion()
        hold = b.hold_ms or DEFAULT_TRANSIENT_HOLD_MS
        if b.motion in MOTION_SCENES or b.hairstyle or b.emotion == "natural":
            if self._play_state_motion("action:" + action["id"], b, hold_ms=hold):
                return
        self._play_transient_bundle(b, hold)

    def get_play_options(self) -> list[tuple[str, str]]:
        """玩一下菜单数据：[(动作名, 标签)]（profile 已配置的动作）。

        模型可以在 profile 里声明 quick_play（展示哪些动作）+ 每个动作的 label
        —— 名字要跟实际播出来的一致，别让菜单写着「转圈圈」结果播的是挥手。
        """
        if self.profile.quick_play:
            names = list(self.profile.quick_play)
        else:
            names = list(_DEFAULT_QUICK_PLAY)
            names.extend(k for k in self.profile.actions
                         if k not in _DEFAULT_QUICK_PLAY)
        out: list[tuple[str, str]] = []
        for name in names:
            spec = self.profile.actions.get(name)
            if spec is None:
                continue
            if spec.label:
                label = spec.label
            elif spec.kind == "item":
                item = self.profile.find_item(spec.item)
                label = item.label if item else spec.item
            else:
                label = _LEGACY_ACTION_LABELS.get(name, name)
            out.append((name, label))
        return out

    def supports_hairstyles(self) -> bool:
        """模型是否自带可切换发型（菜单据此决定是否显示“发型”子菜单）。"""
        return self.profile.hairstyle_category() is not None

    def get_hairstyle_options(self) -> list[tuple[str, str]]:
        """发型菜单：默认发型 + 模型自带发型预设。"""
        cat = self.profile.hairstyle_category()
        if cat is None:
            return []
        out: list[tuple[str, str]] = [("default", "默认发型")]
        out.extend((it.name, it.label) for it in cat.items)
        return out

    def set_hairstyle(self, name: str) -> None:
        """切换发型预设（整组覆写参数）；'default' 全部恢复默认。"""
        cat = self.profile.hairstyle_category()
        if cat is None:
            return
        if name in (None, "", "default", "natural", "__default__"):
            self.activate_menu_item(cat.id, "__default__")
            return
        item = cat.item(name)
        if item is None:
            return
        self.activate_menu_item(cat.id, name)


__all__ = ["Live2DRenderer", "_WEB_ENGINE_AVAILABLE"]
