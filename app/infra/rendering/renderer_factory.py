"""Live2D 工厂：失败交由应用恢复流程处理。"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Callable, Optional

from app.infra.rendering.pet_renderer import PetRenderer

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# 崩溃打点钩子
#
# 原生崩溃（access violation）会直接抹掉整个进程，Python 的 try/except 与日志
# 缓冲都救不回来。所以在动 WebEngine 之前，先把「我正在创建 live2d」这一行
# 落进 crash.log，下次崩溃栈就能看出崩溃点紧跟在哪个阶段之后。
#
# 钩子由 app/main.py 注册（它持有 crash.log 的文件句柄）；animation 层不 import
# main，避免把入口模块拖进渲染器的依赖链，也让工厂本身可以脱离入口单测。
# ---------------------------------------------------------------------------
_crash_mark_hook: Optional[Callable[[str], None]] = None
_live2d_ok_hook: Optional[Callable[[], None]] = None


def set_crash_hooks(*, mark: Optional[Callable[[str], None]] = None,
                    live2d_ok: Optional[Callable[[], None]] = None) -> None:
    """注册崩溃打点 / live2d 健康回调（main.py 启动时调用一次）。"""
    global _crash_mark_hook, _live2d_ok_hook
    _crash_mark_hook = mark
    _live2d_ok_hook = live2d_ok


def _mark_crash_context(stage: str) -> None:
    """记录「即将/正在做 X」的阶段打点；永不抛异常（打点坏了不能拖垮启动）。"""
    log.info("正在创建 live2d: %s", stage)
    hook = _crash_mark_hook
    if hook is None:
        return
    try:
        hook(stage)
    except Exception as e:  # noqa: BLE001
        log.debug("crash mark 钩子失败: %s", e)


def notify_live2d_healthy() -> None:
    """live2d 真的跑起来了（模型 ready）→ 通知外层清掉启动崩溃守卫。"""
    hook = _live2d_ok_hook
    if hook is None:
        return
    try:
        hook()
    except Exception as e:  # noqa: BLE001
        log.debug("live2d 健康钩子失败: %s", e)


def _qapp_ready() -> bool:
    """QApplication 是否已经创建。

    QWebEngine 只允许在 QApplication 存在之后实例化。在事件循环之前建
    QWebEngineView/QWebEnginePage，Windows 上会直接 access violation 把整个
    进程带走（crash.log 里 6 次崩溃全停在这条路径上），而那种崩溃 Python 侧
    连 except 的机会都没有。所以这一条是「创建顺序」的硬前置条件。
    """
    try:
        from app.core.qt.qt_compat import QApplication
        return QApplication.instance() is not None
    except Exception as e:  # noqa: BLE001
        log.debug("查询 QApplication 失败: %s", e)
        return False


def _renderer_usable(renderer) -> bool:
    """创建后的自检：Live2DRenderer 必须拿得到一个可挂载的 widget。

    构造没抛异常 ≠ 可用（比如 WebEngine 延迟创建失败后页是空的）。
    这里只做最小契约检查，免得半成品渲染器把 PetWindow 后面一串调用带崩。
    """
    if renderer is None:
        return False
    try:
        return renderer.get_widget() is not None
    except Exception as e:  # noqa: BLE001
        log.debug("渲染器自检失败: %s", e)
        return False


class Live2DUnavailable(RuntimeError):
    """模型或 WebEngine 不可用，应用应保留托盘与设置入口。"""


def create_renderer(*, window_size, scale=1.0, live2d_model_dir=None,
                    live2d_hide_watermark=True, live2d_random_exp_cfg=None,
                    live2d_max_fps=30, live2d_idle_fps=12,
                    live2d_scene_dir=None) -> PetRenderer:
    model = Path(live2d_model_dir) if live2d_model_dir else None
    if model is None or not model.is_dir() or not any(model.glob("*.model3.json")):
        raise Live2DUnavailable("请选择含有 *.model3.json 的有效 Live2D 模型目录")
    if not _qapp_ready():
        raise Live2DUnavailable("QApplication 尚未创建，无法加载 Live2D")
    try:
        from app.infra.rendering.live2d_renderer import Live2DRenderer, _WEB_ENGINE_AVAILABLE
    except ImportError as exc:
        raise Live2DUnavailable("Live2D 依赖缺失，请安装 PyQtWebEngine") from exc
    if not _WEB_ENGINE_AVAILABLE:
        raise Live2DUnavailable("Live2D 需要 PyQtWebEngine，请安装后重试")
    _mark_crash_context("live2d:construct")
    renderer = None
    try:
        renderer = Live2DRenderer(model_dir=model,
            widget_size=(window_size.width(), window_size.height()), scale=scale,
            hide_watermark=live2d_hide_watermark, random_exp_cfg=live2d_random_exp_cfg,
            max_fps=live2d_max_fps, idle_fps=live2d_idle_fps, scene_dir=live2d_scene_dir)
        if not _renderer_usable(renderer):
            raise Live2DUnavailable("Live2D 没有可挂载的显示控件")
        return renderer
    except Exception as exc:
        if renderer is not None:
            renderer.shutdown()
        raise Live2DUnavailable(f"Live2D 创建失败：{exc}") from exc


__all__ = ["create_renderer", "Live2DUnavailable", "set_crash_hooks", "notify_live2d_healthy"]
