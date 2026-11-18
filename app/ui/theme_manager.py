"""在现有窗口和新建窗口间同步界面主题。"""
from __future__ import annotations

import re
import sys

from app.core.qt.qt_compat import QApplication, QColor, QEvent, QObject, QTextCursor, QTimer, QWidget
from app.core.qt.ui_theme import DARK, LIGHT, current_token


def _value_index() -> dict:
    """色值（小写）-> 使用该色值的令牌名列表。

    反查色值必须先知道命中几个：同一个色值可能对应语义完全不同的令牌
    （#FFFFFF 同时是气泡底、对话框底和遮罩文字），只有唯一命中才能确定换哪个色。
    """
    index: dict = {}
    for key, value in LIGHT.items():
        index.setdefault(value.lower(), []).append(key)
    return index


# 色值 -> 令牌名列表（令牌表是静态的，算一次就够）
_VALUE_INDEX = _value_index()


def _rgba_with_alpha(color: str, alpha: str) -> str:
    """把令牌色值换成 rgba 字符串，alpha 用样式里给的那个。

    令牌色值可能是 3 位（#abc）、6 位（#abcdef）或 8 位（#abcdef12，自带 alpha）。
    3 位要展开成 6 位；8 位自带的 alpha 要乘上去，不能默默丢掉。
    认不出的色值返回空串由调用方原样保留 —— 这里绝不抛异常，
    translate() 一旦抛异常会把整个主题系统带崩。
    """
    text = color.lstrip("#")
    if len(text) == 3:
        text = "".join(ch * 2 for ch in text)
    try:
        if len(text) == 6:
            rgb, token_alpha = text, 1.0
        elif len(text) == 8:
            rgb, token_alpha = text[:6], int(text[6:8], 16) / 255.0
        else:
            return ""
        if token_alpha != 1.0:
            alpha = ("%.3f" % (float(alpha) * token_alpha)).rstrip("0").rstrip(".")
        return "rgba(%d,%d,%d,%s)" % (int(rgb[0:2], 16), int(rgb[2:4], 16),
                                     int(rgb[4:6], 16), alpha)
    except ValueError:
        return ""


class ThemeManager(QObject):
    # 十六进制色值：既有的深色反查用
    _HEX_RE = re.compile(r"#[0-9a-fA-F]{6}\b|#[0-9a-fA-F]{3}\b")
    # 半透明色：只认逗号式小写 rgba(r,g,b,a)，alpha 是数字（0-255 与 0.0-1.0 都认）。
    # 其它写法（RGB(...)、rgba(255 255 255 / 50%)）不匹配，原样保留。
    _RGBA_RE = re.compile(
        r"rgba\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*([0-9.]+)\s*\)")
    # 令牌占位符：@bubble-bg
    _TOKEN_RE = re.compile(r"@([A-Za-z0-9_-]+)")
    # 十六进制反查只认界面 chrome 令牌：chat-* / mood-* 是语义色板
    # （聊天调色板与桌宠心情色），它们按名字解析，不参与反查 ——
    # 否则同一个色值在两处出现时说不清是哪个语义，深色下会把
    # 「记忆分类色」这类刻意保留的语义色板悄悄换成聊天调色板的颜色。
    _REVERSE_LOOKUP_SKIP = ("chat-", "mood-")

    def __init__(self, app):
        super().__init__(app)
        self.app = app
        self.mode = "system"
        self.dark = False
        self._applying = False
        self._base_palette = app.palette()
        self._timer = QTimer(self)
        self._timer.setInterval(30000)
        self._timer.timeout.connect(self._system_changed)
        app.installEventFilter(self)

    def _system_dark(self):
        if sys.platform == "win32":
            try:
                import winreg
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                    r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as key:
                    return not bool(winreg.QueryValueEx(key, "AppsUseLightTheme")[0])
            except OSError:
                return False
        hints = self.app.styleHints()
        scheme = getattr(hints, "colorScheme", lambda: None)()
        return "Dark" in str(scheme) if scheme is not None else self._base_palette.window().color().lightness() < 128

    def _system_changed(self):
        if self.mode == "system" and self.dark != self._system_dark():
            self.set_mode("system")

    def _token_color(self, match):
        """把 @令牌名 换成本主题的色值；令牌不存在就原样保留。"""
        try:
            return current_token(match.group(1), self.app, dark=self.dark)
        except KeyError:
            return match[0]

    def translate(self, stylesheet):
        # 令牌占位符先解析：浅色模式也要解析（QSS 没有变量，只能在这里换成实色）。
        # 解析出来的色值不会被下面的反查再改一次：两张表里没有相同的色值。
        out = self._TOKEN_RE.sub(self._token_color, stylesheet)
        if not self.dark:
            return out
        mapping = {value.lower(): DARK[key] for key, value in LIGHT.items()
                   if not key.startswith(self._REVERSE_LOOKUP_SKIP)}
        mapping[LIGHT["text"].lower()] = DARK["text"]
        mapping.update({"#ffffff": DARK["card"], "#fff": DARK["bg"],
                        "#2c2c38": DARK["text"], "#e9d6db": DARK["accent-bg-d"],
                        "#8e8e93": DARK["sub"]})

        def _rgba(match):
            r, g, b, alpha = match.groups()
            source = "#%02x%02x%02x" % (int(r), int(g), int(b))
            names = _VALUE_INDEX.get(source, ())
            if len(names) != 1:
                # 命中 0 个或多个令牌都不换色：多个令牌同色时说不清是哪个语义，
                # 换了会把气泡底改成遮罩底这种串色（既有 rgba 样式必须逐字不变）。
                return match[0]
            return _rgba_with_alpha(DARK[names[0]], alpha) or match[0]

        out = self._RGBA_RE.sub(_rgba, out)
        return self._HEX_RE.sub(lambda m: mapping.get(m[0].lower(), m[0]), out)

    def _update_widget(self, widget):
        if self._applying:
            return
        self._applying = True
        try:
            current = widget.styleSheet()
            applied = widget.property("petThemeAppliedQss")
            original = widget.property("petThemeSourceQss")
            if original is None or current != applied:
                original = current
                widget.setProperty("petThemeSourceQss", original)
            updated = self.translate(original)
            widget.setProperty("petThemeAppliedQss", updated)
            if updated != current:
                widget.setStyleSheet(updated)
            if widget.objectName() in {"chat_view", "tools_panel"}:
                self._update_document(widget)
        finally:
            self._applying = False

    def _update_document(self, widget):
        from app.ui.ui_style import chat_color_map, chat_md_css
        mode = "dark" if self.dark else "light"
        previous = widget.property("petDocumentTheme") or "light"
        document = widget.document()
        document.setDefaultStyleSheet(chat_md_css(mode))
        widget.setProperty("petDocumentTheme", mode)
        if previous == mode:
            return
        mapping = chat_color_map(previous, mode)

        def recolor(fmt):
            changed = False
            for get, set_ in ((fmt.foreground, fmt.setForeground), (fmt.background, fmt.setBackground)):
                brush = get()
                target = mapping.get(brush.color().name().lower()) if brush.style() else None
                if target:
                    set_(QColor(target))
                    changed = True
            for side in ("", "top", "bottom", "left", "right"):
                name = side + "BorderBrush" if side else "borderBrush"
                getter = getattr(fmt, name, None)
                if getter is None:
                    continue
                brush = getter()
                target = mapping.get(brush.color().name().lower()) if brush.style() else None
                if target:
                    getattr(fmt, "set" + name[0].upper() + name[1:])(QColor(target))
                    changed = True
            return changed

        def recolor_frames(frame):
            fmt = frame.frameFormat()
            if recolor(fmt):
                frame.setFrameFormat(fmt)
            if hasattr(frame, "cellAt"):
                visited = set()
                for row in range(frame.rows()):
                    for column in range(frame.columns()):
                        cell = frame.cellAt(row, column)
                        key = (cell.row(), cell.column())
                        if key in visited:
                            continue
                        visited.add(key)
                        fmt = cell.format().toTableCellFormat()
                        if recolor(fmt):
                            cell.setFormat(fmt)
            for child in frame.childFrames():
                recolor_frames(child)

        characters, blocks = [], []
        block = document.begin()
        while block.isValid():
            fmt = block.blockFormat()
            if recolor(fmt):
                blocks.append((block.position(), fmt))
            iterator = block.begin()
            while not iterator.atEnd():
                fragment = iterator.fragment()
                if fragment.isValid():
                    fmt = fragment.charFormat()
                    if recolor(fmt):
                        characters.append((fragment.position(), fragment.length(), fmt))
                iterator += 1
            block = block.next()
        cursor = QTextCursor(document)
        cursor.beginEditBlock()
        recolor_frames(document.rootFrame())
        for position, fmt in blocks:
            cursor.setPosition(position)
            cursor.setBlockFormat(fmt)
        for position, length, fmt in characters:
            cursor.setPosition(position)
            cursor.setPosition(position + length, QTextCursor.KeepAnchor)
            cursor.setCharFormat(fmt)
        cursor.endEditBlock()

    def set_mode(self, mode):
        self.mode = mode if mode in {"system", "light", "dark"} else "system"
        self.dark = self.mode == "dark" or (self.mode == "system" and self._system_dark())
        self.app.setProperty("petTheme", "dark" if self.dark else "light")
        palette = self.app.palette()
        tokens = DARK if self.dark else LIGHT
        for role, key in (("Window", "bg"), ("Base", "card"), ("AlternateBase", "surface-sunken"),
                          ("WindowText", "text"), ("Text", "text"), ("Button", "card"),
                          ("ButtonText", "text"), ("Highlight", "accent"), ("HighlightedText", "bg")):
            palette.setColor(getattr(palette, role), QColor(tokens[key]))
        self.app.setPalette(palette)
        for widget in QApplication.allWidgets():
            self._update_widget(widget)
        self._timer.start() if self.mode == "system" else self._timer.stop()

    def eventFilter(self, obj, event):
        if isinstance(obj, QWidget) and event.type() in (QEvent.Polish, QEvent.Show, QEvent.StyleChange):
            self._update_widget(obj)
        return False


def install_theme(mode="system"):
    app = QApplication.instance()
    if app is None:
        return None
    manager = getattr(app, "_pet_theme_manager", None)
    if manager is None:
        manager = app._pet_theme_manager = ThemeManager(app)
    manager.set_mode(mode)
    return manager
