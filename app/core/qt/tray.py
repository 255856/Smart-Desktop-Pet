"""系统托盘菜单：右键托盘图标 → 显示/隐藏桌宠 / 打开聊天 / 退出。"""

from __future__ import annotations

from app.core.paths import app_root
from pathlib import Path
from typing import Optional

from app.core.qt.qt_compat import (
    QAction, QApplication, QIcon, QMenu, QObject, QStyle, QSystemTrayIcon,
)
from app.ui import ui_style


class TrayController(QObject):
    """封装 QSystemTrayIcon，避免主程序被菜单代码淹没。"""

    def __init__(self, app_name: str, icon_path: Optional[Path] = None, parent: Optional[QObject] = None):
        super().__init__(parent)
        self.app_name = app_name
        icon = self._make_icon(icon_path)
        self.tray = QSystemTrayIcon(icon)
        self.tray.setToolTip(app_name)

        menu = QMenu()

        self.act_show = QAction("显示桌宠", menu)
        self.act_hide = QAction("隐藏桌宠", menu)
        self.act_chat = QAction("打开聊天", menu)
        self.act_inbox = QAction("收件箱", menu)
        self.act_console = QAction("控制台…", menu)
        self.act_console.setToolTip("在浏览器打开控制台（设置 / 记忆 / 调试） http://127.0.0.1:8766")
        self.act_quit = QAction("退出", menu)

        # 开发类入口收进高级子菜单：日常菜单只留主人真正常用的几项。
        # （顶层 7 项：显示 / 隐藏 / 聊天 / 收件箱 / 控制台 / 高级 / 退出）
        advanced = QMenu("高级", menu)
        self.act_trace = QAction("会话与诊断", advanced)
        self.act_trace.setToolTip("打开可视化调试控制台 http://127.0.0.1:8766")
        self.act_memory = QAction("管理长期记忆", advanced)
        self.act_demo = QAction("Live2D Demo", advanced)
        self.act_demo.setToolTip("在浏览器打开本地 Live2D 演示页 http://127.0.0.1:8765")
        advanced.addAction(self.act_trace)
        advanced.addAction(self.act_memory)
        advanced.addAction(self.act_demo)

        menu.addAction(self.act_show)
        menu.addAction(self.act_hide)
        menu.addSeparator()
        menu.addAction(self.act_chat)
        menu.addAction(self.act_inbox)
        menu.addAction(self.act_console)
        menu.addAction(advanced.menuAction())
        menu.addSeparator()
        menu.addAction(self.act_quit)

        # 退出配一个含义正确的系统图标（关闭）。Qt 标准图标里没有信封 / 收件箱，
        # 剩下的项就不配图标 —— 桌宠精灵图不是「退出」的含义，不能拿来顶替。
        style = QApplication.style()
        if style is not None:
            self.act_quit.setIcon(
                style.standardIcon(QStyle.StandardPixmap.SP_DialogCloseButton))

        ui_style.style_menu(menu)   # 与右键菜单同款圆角卡片皮肤
        self.tray.setContextMenu(menu)
        self.tray.show()

    def _make_icon(self, path: Optional[Path]) -> QIcon:
        if path and path.is_file():
            return QIcon(str(path))
        # 退化：项目内的 fallback（路径参数相对 cwd）
        body = Path("assets/sprites/body_front.png")
        if body.is_file():
            return QIcon(str(body))
        # 退化 2：项目根下的默认第一帧
        try:
            here = app_root()
            first_idle = next(iter((here / "assets/sprites").glob("*/A_000_*.png")), None)
            if first_idle is not None:
                return QIcon(str(first_idle))
        except Exception:
            pass
        # 退化 3：直接返回空 QIcon。托盘显示一个空图标，不报错
        return QIcon()

    def notify(self, title: str, msg: str, duration_ms: int = 4000) -> None:
        if self.tray.supportsMessages():
            self.tray.showMessage(title, msg, QSystemTrayIcon.MessageIcon.Information, duration_ms)
