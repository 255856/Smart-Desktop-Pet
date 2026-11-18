"""屏幕预算及 Windows 原生字体下的小游戏操作可达性。"""
import os
from pathlib import Path
import subprocess
import sys
import textwrap

import pytest

from app.ui.games.fit import fit_cell, fit_window_height


def test_cell_budget_uses_each_boards_grid():
    assert fit_cell(720, chrome=380, cell_max=40, cell_min=28, spans=9) == 37
    assert fit_cell(720, chrome=300) == 28


def test_tiny_screen_takes_priority_over_preferred_minimum():
    assert fit_window_height(180, 720) == 180


@pytest.mark.skipif(sys.platform != "win32", reason="验证 Windows 原生字体与布局")
def test_native_windows_fit_and_controls_remain_reachable():
    # 单独进程避免已有 QApplication 的 offscreen 后端掩盖原生字体行高差异。
    script = textwrap.dedent('''
        from app.core.platform.msvc_runtime import preload_system_msvc_runtime
        preload_system_msvc_runtime()
        from app.core.qt.qt_compat import QApplication, Qt
        from app.ui.theme_manager import install_theme
        from app.ui.games import fit
        from app.ui.games.gomoku_window import GomokuWindow
        from app.ui.games.xiangqi_window import XiangqiWindow
        from app.ui.games.werewolf_window import WerewolfWindow

        app = QApplication([])
        install_theme("light")
        for height in (360, 614, 2000):
            fit.available_height = lambda: height
            for cls, control_name, preferred in (
                (GomokuWindow, "btn_again", 720),
                (XiangqiWindow, "btn_again", 720),
                (WerewolfWindow, "action_box", 920),
            ):
                win = cls()
                win.setAttribute(Qt.WA_DontShowOnScreen)
                win.show()
                app.processEvents()
                assert win.height() == min(height, preferred), (cls.__name__, win.height())
                scroll = win.layout().itemAt(0).widget()
                control = getattr(win, control_name)
                scroll.ensureWidgetVisible(control, 0, 0)
                app.processEvents()
                viewport = scroll.viewport()
                top = control.mapTo(viewport, control.rect().topLeft()).y()
                bottom = control.mapTo(viewport, control.rect().bottomLeft()).y()
                assert 0 <= top <= bottom < viewport.height(), (cls.__name__, top, bottom)
                win.close()
                win.deleteLater()
                app.processEvents()
    ''')
    result = subprocess.run(
        [sys.executable, "-c", script], cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, "QT_QPA_PLATFORM": "windows"},
        capture_output=True, text=True, encoding="utf-8", timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
