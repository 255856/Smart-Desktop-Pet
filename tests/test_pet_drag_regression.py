# -*- coding: utf-8 -*-
"""拖拽相关的结构守卫（不构造 Qt 窗口，避免 offscreen/WebEngine 原生崩溃）。

背景：Live2D 的 QWebEngineView 是事件循环首帧才建的。PetWindow 构造期那次
递归装事件过滤器覆盖不到它，所以渲染器建好后必须回调上层补装。
（实测：ChildAdded 那条路通常也能兜住，但那是时序巧合，不能依赖。）
"""
from __future__ import annotations

import inspect
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def test_live2d_renderer_exposes_webengine_hook():
    from app.infra.rendering.live2d_renderer import Live2DRenderer

    assert hasattr(Live2DRenderer, "set_webengine_hook"), "渲染器没有『WebEngine 就绪』回调入口"
    src = inspect.getsource(Live2DRenderer._build_webengine)
    assert "_webengine_hook" in src, "_build_webengine 没有调用就绪回调 —— 后来的 view 收不到拖动"


def test_petwindow_registers_the_hook():
    from app.ui.pet_window import PetWindow

    src = inspect.getsource(PetWindow.__init__)
    assert "set_webengine_hook" in src, (
        "PetWindow 没注册 WebEngine 就绪回调：延迟建出来的 Live2D view 上不会装事件过滤器，"
        "表现就是「拖不动、右键没反应」")


def test_hook_is_optional_for_sprite_renderer():
    """sprite 渲染器没有延迟 view —— 取不到回调也不许报错（YAGNI：别为它加空方法）。"""
    src = inspect.getsource(sys.modules["app.ui.pet_window"].PetWindow.__init__)
    assert "getattr(self.renderer" in src and "callable(_hook)" in src, (
        "注册回调时必须容错（sprite 渲染器没有这个方法）")
