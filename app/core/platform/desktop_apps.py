"""启动、窗口匹配和搜索共用的桌面应用名。"""
import re
import unicodedata

PROCESSES = {
    "记事本": ("notepad.exe",),
    "计算器": ("calculatorapp.exe", "calculator.exe", "calc.exe"),
    "Edge": ("msedge.exe",),
    "Chrome": ("chrome.exe",),
    "网易云音乐": ("cloudmusic.exe",),
}
BROWSERS = frozenset({"Edge", "Chrome"})
SEARCH_APPS = BROWSERS | {"网易云音乐"}
_ALIASES = {exe.removesuffix(".exe"): name for name, exes in PROCESSES.items() for exe in exes}
_ALIASES.update({name.casefold(): name for name in PROCESSES})
_ALIASES.update({
    "计数器": "计算器", "microsoftedge": "Edge", "edge浏览器": "Edge", "microsoftedge浏览器": "Edge",
    "谷歌浏览器": "Chrome", "googlechrome": "Chrome", "chrome浏览器": "Chrome", "googlechrome浏览器": "Chrome",
    "网易云": "网易云音乐", "neteasecloudmusic": "网易云音乐",
})


def app_name(label: str) -> str | None:
    name = re.sub(r"\s+", "", unicodedata.normalize("NFKC", label)).casefold()
    return _ALIASES.get(name.removesuffix(".exe"))
