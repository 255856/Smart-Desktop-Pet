"""PetRenderer 工厂：根据配置选 sprite / live2d。"""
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


def create_renderer(
    renderer_type: str,
    *,
    sprite_dir: Path,
    fallback_image: Optional[Path] = None,
    window_size,
    scale: float = 1.0,
    live2d_model_dir: Optional[Path] = None,
    live2d_hide_watermark: bool = True,
    live2d_random_exp_cfg: Optional[dict] = None,
    live2d_max_fps: int = 30,
    live2d_idle_fps: int = 12,
    live2d_scene_dir: Optional[Path] = None,
) -> PetRenderer:
    """根据 cfg 创建对应渲染器。

    Args:
        renderer_type: "sprite" | "live2d"
        sprite_dir: sprite 资源目录（fallback_image 兜底图）
        fallback_image: sprite 模式下找不到动画时的兜底
        window_size: QSize，目标渲染区尺寸
        scale: sprite 预缩放系数；live2d 时传给 PIXI 缩放
        live2d_model_dir: live2d 模型根目录（含 model3.json）
        live2d_hide_watermark: live2d 模式下是否隐藏模型自带的 WaterMark 水印图层
        live2d_random_exp_cfg: 挂机随机表情 {enabled, min_s, max_s}（来自 config）

    Returns:
        PetRenderer 实例（sprite 总是成功；live2d 失败会回退到 sprite）
    """
    if renderer_type == "live2d":
        return _try_create_live2d(
            sprite_dir=sprite_dir,
            fallback_image=fallback_image,
            window_size=window_size,
            scale=scale,
            live2d_model_dir=live2d_model_dir,
            live2d_hide_watermark=live2d_hide_watermark,
            live2d_random_exp_cfg=live2d_random_exp_cfg,
            live2d_max_fps=live2d_max_fps,
            live2d_idle_fps=live2d_idle_fps,
            live2d_scene_dir=live2d_scene_dir,
        )
    # 默认 / 显式 sprite
    return _create_sprite(
        sprite_dir=sprite_dir,
        fallback_image=fallback_image,
        window_size=window_size,
        scale=scale,
    )


def _create_sprite(*, sprite_dir, fallback_image, window_size, scale) -> PetRenderer:
    """创建 sprite 渲染器（永远成功）。"""
    from app.infra.rendering.sprite_renderer import SpriteRenderer
    return SpriteRenderer(
        sprite_dir=sprite_dir,
        fallback_image=fallback_image,
        window_size=window_size,
        scale=scale,
    )


def _fallback_sprite(*, sprite_dir, fallback_image, window_size, scale,
                     reason: str) -> PetRenderer:
    """统一的回落路径：记日志 + 交给 sprite 渲染器。

    回落本身就是「live2d 这条路已经不可用」的结论，顺手通知外层清掉启动守卫，
    否则下次启动会误以为上一次是崩在 live2d 上。
    """
    log.warning("Live2D 不可用（%s）；回落到 sprite 渲染", reason)
    notify_live2d_healthy()
    return _create_sprite(sprite_dir=sprite_dir, fallback_image=fallback_image,
                          window_size=window_size, scale=scale)


def _try_create_live2d(*, sprite_dir, fallback_image, window_size, scale,
                       live2d_model_dir, live2d_hide_watermark=True,
                       live2d_random_exp_cfg=None, live2d_max_fps=30,
                       live2d_idle_fps=12, live2d_scene_dir=None) -> PetRenderer:
    """尝试创建 Live2D 渲染器；失败 fallback 到 sprite（本函数永不向上抛）。"""
    if not live2d_model_dir:
        return _fallback_sprite(
            sprite_dir=sprite_dir, fallback_image=fallback_image,
            window_size=window_size, scale=scale,
            reason="renderer=live2d 但未配置 pet.live2d.model_dir")
    if not live2d_model_dir.is_dir():
        return _fallback_sprite(
            sprite_dir=sprite_dir, fallback_image=fallback_image,
            window_size=window_size, scale=scale,
            reason=f"模型目录不存在: {live2d_model_dir}")
    # 检查 model3.json 是否存在
    candidates = list(live2d_model_dir.glob("*.model3.json"))
    if not candidates:
        return _fallback_sprite(
            sprite_dir=sprite_dir, fallback_image=fallback_image,
            window_size=window_size, scale=scale,
            reason=f"模型目录没有 model3.json: {live2d_model_dir}")

    # 顺序约束（在 import PyQtWebEngine 之前就判断）：没有 QApplication 就绝不碰
    # WebEngine —— 那种情况下实例化它会直接把进程带走，Python 拦不住。
    if not _qapp_ready():
        return _fallback_sprite(
            sprite_dir=sprite_dir, fallback_image=fallback_image,
            window_size=window_size, scale=scale,
            reason="QApplication 尚未创建，禁止实例化 QWebEngine")

    try:
        from app.infra.rendering.live2d_renderer import Live2DRenderer, _WEB_ENGINE_AVAILABLE
    except ImportError as e:
        return _fallback_sprite(
            sprite_dir=sprite_dir, fallback_image=fallback_image,
            window_size=window_size, scale=scale,
            reason=f"Live2DRenderer import 失败: {e}")

    if not _WEB_ENGINE_AVAILABLE:
        return _fallback_sprite(
            sprite_dir=sprite_dir, fallback_image=fallback_image,
            window_size=window_size, scale=scale,
            reason="PyQtWebEngine 不可用（pip install PyQtWebEngine 后可启用 Live2D）")

    # 崩溃点之前的最后一行落盘打点：下一次原生崩溃时，crash.log 里这条就是线索
    _mark_crash_context("live2d:construct")
    renderer = None
    try:
        renderer = Live2DRenderer(
            model_dir=live2d_model_dir,
            widget_size=(window_size.width(), window_size.height()),
            scale=scale,
            hide_watermark=live2d_hide_watermark,
            random_exp_cfg=live2d_random_exp_cfg,
            max_fps=live2d_max_fps,
            idle_fps=live2d_idle_fps,
            scene_dir=live2d_scene_dir,
        )
        if not _renderer_usable(renderer):
            raise RuntimeError("Live2DRenderer 自检失败（没有可挂载的 widget）")
        log.info("Live2DRenderer 已创建: %s", live2d_model_dir)
        return renderer
    except Exception as e:  # noqa: BLE001
        log.exception("Live2DRenderer 创建失败: %s", e)
        # 半成品要收干净：HTTP 服务线程/占位窗口不能留在进程里
        if renderer is not None:
            try:
                renderer.shutdown()
            except Exception as e2:  # noqa: BLE001
                log.debug("回收半成品 Live2DRenderer 失败: %s", e2)
        return _fallback_sprite(
            sprite_dir=sprite_dir, fallback_image=fallback_image,
            window_size=window_size, scale=scale,
            reason=f"创建失败: {type(e).__name__}: {e}")


__all__ = ["create_renderer", "set_crash_hooks", "notify_live2d_healthy"]
