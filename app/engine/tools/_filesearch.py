"""按文件名 / 内容在指定目录递归搜索文件。沙箱 = 家目录 + 项目根(cwd)。

**白名单只有一份实现**：safe_roots()。_file.py 里的 read_file / read_text_file /
edit_file / multi_edit 都调它，不再出现「同一个注册表、两套白名单」——
以前 _file.py 只认家目录，于是 cwd=项目根时 read_file("README.md") 被拒。
"""
from __future__ import annotations

import logging
import os
import re
import time
from pathlib import Path

from ._core import ToolRegistry, is_under_any
from ._decorator import tool

log = logging.getLogger(__name__)

# 沙箱根：用户家目录 + 项目根(cwd) + 主程序可追加的「项目目录」
# 设计：默认允许家目录内 + 当前项目根内访问(防越权读系统目录);主程序
# (chat_window 启动时)可以调 set_extra_safe_roots() 再追加目录。
# 这些根一起走 is_under_any() 校验,不在白名单里的路径一律拒绝。
_HOME = Path.home()
_extra_safe_roots: list[Path] = []

# 这些环境变量指向的目录永远是系统目录：即便它恰好是 cwd / 被追加进白名单，
# 也不许当项目根放行（安全底线不能因为「cwd 恰好是 C:\Windows」就塌掉）。
_FORBIDDEN_ROOT_ENVS = ("SystemRoot", "windir", "ProgramFiles",
                        "ProgramFiles(x86)", "ProgramW6432", "ProgramData")


def set_extra_safe_roots(paths: list) -> None:
    """主程序在 chat_window 启动时调用,把项目目录加进沙箱白名单。

    Args:
        paths: 额外的允许根目录路径列表。每个会被 resolve() 后判定,
               路径不存在/无法 resolve 时记 WARNING 但不抛(避免启动失败)。
    """
    global _extra_safe_roots
    out: list[Path] = []
    for p in paths or []:
        try:
            out.append(Path(p).resolve())
        except (OSError, RuntimeError, ValueError) as e:
            log.warning("set_extra_safe_roots: 跳过 %s (%s)", p, e)
    _extra_safe_roots = out


def get_extra_safe_roots() -> list[Path]:
    return list(_extra_safe_roots)


# ---------------------------------------------------------------------------
# 白名单（唯一实现）：家目录 + 项目根(cwd) + 主程序追加根
# ---------------------------------------------------------------------------

def _is_forbidden_root(p: Path) -> bool:
    """系统目录不许当项目根（盘符根 / C:/Windows / Program Files 等）。"""
    try:
        rp = Path(p).resolve()
    except (OSError, RuntimeError, ValueError):
        return True
    if rp.parent == rp:          # 盘符根、/ 根
        return True
    for key in _FORBIDDEN_ROOT_ENVS:
        base = os.environ.get(key)
        if not base:
            continue
        if is_under_any(rp, [Path(base)]):
            return True
    return False


def project_roots() -> list[Path]:
    """项目根：进程 cwd（桌宠在项目目录里启动时就是项目根）+ 主程序追加的根。

    顺序有意义：cwd 在最前，相对路径与默认搜索根都优先落在它上面。
    """
    roots: list[Path] = []
    try:
        roots.append(Path.cwd())
    except (OSError, RuntimeError, ValueError):    # pragma: no cover - 极端环境
        pass
    roots.extend(_extra_safe_roots)
    # 系统目录永远不进白名单：万一桌宠是从 C:\Windows 这类地方被启动的，
    # 也不能因为「那是 cwd」就把整个系统目录放行。
    return [r for r in roots if not _is_forbidden_root(r)]


def safe_roots(home: Path | None = None) -> list[Path]:
    """沙箱白名单的唯一权威：家目录 + 项目根 + 追加根。

    Args:
        home: 家目录；调用方传自己的模块级 _HOME，好让测试能重定向它
              （_file.py / _filesearch.py 各自留一个 _HOME 符号是历史原因，
              但**白名单组成规则**只有这一处）。
    """
    h = Path(home) if home is not None else _HOME
    return [h] + project_roots()


def default_root() -> Path:
    """默认搜索根 = 项目根(cwd)；家目录只在**显式**指定 directory 时用。

    以前默认是 ~/Desktop：模型问「这个项目里 X 在哪」会被带去扫桌面，
    然后拿桌面/别的项目的命中当答案。
    """
    for r in project_roots():
        try:
            if r.is_dir() and not _is_forbidden_root(r):
                return r
        except OSError:
            continue
    return _HOME


def resolve_base(directory: str) -> Path:
    """把 directory 参数解析成绝对路径：相对路径按项目根(cwd)解析。

    空 → default_root()；"~/x" → 家目录；"./x" → cwd/x。
    """
    raw = (directory or "").strip()
    if not raw:
        return default_root()
    d = Path(raw).expanduser()
    if not d.is_absolute():
        d = default_root() / d
    return d


def describe_roots(home: Path | None = None) -> str:
    """把白名单渲染成一行，拒绝文案里要如实告诉模型「允许哪儿」。"""
    return "、".join(str(r) for r in safe_roots(home))


# 递归扫描的硬上限：rglob 会一路走进整个目录树，若不设限，
# 在 Desktop 下挂了大项目 / node_modules 的机器上可能跑好几分钟。
# 工具在 agent 里是 asyncio.to_thread 同步执行，一个卡住的工具会
# 阻塞整轮对话（用户看到桌宠一直「思考中」且无法取消），所以必须有时间预算。
_MAX_VISIT = 20000        # 最多遍历多少个条目
_TIME_BUDGET_S = 8.0      # 最多花多少秒

# 单文件读取上限（grep 跳过的最大字节数；超大的二进制文件直接跳过，
# 不然 OpenCV 这种几十 MB 的视频转码缓存会把一次 grep 拖死）。
_MAX_FILE_BYTES = 2 * 1024 * 1024   # 2 MiB


def _is_safe_path(p: Path) -> bool:
    """路径必须在「家目录 / 项目根 / 主程序追加根」之内（防止越权）。

    用 relative_to 做路径语义比较；str.startswith 的前缀比较会让
    C:\\Users\\alice-backup 通过 C:\\Users\\alice 的检查。
    """
    return is_under_any(p, safe_roots(_HOME))


def _fmt_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.1f}{unit}"
        n //= 1024
    return f"{n}TB"


def _matches_include(name: str, include: str) -> bool:
    """文件名 glob 匹配：支持 `*.py` / `foo*.txt` 这类简单模式。

    用 fnmatch 而非完整 glob 语义；足够覆盖 99% 场景，
    且行为可预测（`**` 这种递归语义各家库不一致）。
    """
    import fnmatch
    return fnmatch.fnmatch(name, include)


def _iter_text_files(base: Path, include: str, state: dict):
    """遍历 base 下可参与 grep 的文件，跳过大文件 / 二进制。

    state 是调用方传进来的可变字典（visited / truncated）——生成器一旦
    break 就再也没机会 yield，**只有共享状态**才能让调用方知道「扫描没走完」。
    以前把 truncated 塞进 yield 的元组里，退出前的最后一次 yield 永远是
    False，于是 grep 在扫到 20000 条目上限时照样宣布「未找到」——假结论。
    """
    deadline = time.monotonic() + _TIME_BUDGET_S
    for p in base.rglob("*"):
        state["visited"] += 1
        if state["visited"] > _MAX_VISIT or time.monotonic() > deadline:
            state["truncated"] = True
            return
        if not p.is_file():
            continue
        if include and not _matches_include(p.name, include):
            continue
        try:
            size = p.stat().st_size
        except OSError:
            continue
        if size > _MAX_FILE_BYTES:
            continue
        yield p


def deny_outside(base: Path) -> str:
    """越权拒绝文案：如实列出允许的根目录 + 可操作的下一步。"""
    return (f"错误：路径不在沙箱内（拒绝 {base}）。"
            f"允许的根目录：{describe_roots(_HOME)}。"
            f"可在 config.yaml 加 llm.project_dirs 把别的目录放行。")


def register(reg: ToolRegistry) -> None:
    """注册文件搜索工具。"""

    @tool(
        description="在指定目录（默认当前项目根，即进程 cwd）递归搜文件名含 keyword 的文件。"
                    "沙箱 = 家目录 + 项目根，禁止越权读系统目录。",
        parameters={"type": "object",
                    "properties": {
                        "keyword": {"type": "string",
                                    "description": "文件名子串（大小写不敏感）"},
                        "directory": {"type": "string",
                                      "description": "搜索目录，绝对路径或 ~/xxx，空则桌面"},
                        "limit": {"type": "integer", "minimum": 1, "maximum": 500,
                                  "description": "最多返回几条"},
                    },
                    "required": ["keyword"]},
    )
    def search_files(keyword: str, directory: str = "", limit: int = 50) -> str:
        """在指定目录（默认当前项目根）递归搜文件名含 keyword 的文件。"""
        if not keyword or not keyword.strip():
            return "错误：keyword 不能为空"
        base = resolve_base(directory)
        if not _is_safe_path(base):
            return deny_outside(base)
        if not base.exists():
            return f"目录不存在：{base}"
        limit = max(1, min(int(limit if limit else 50), 500))
        matches = []
        kw = keyword.lower()
        visited = 0
        deadline = time.monotonic() + _TIME_BUDGET_S
        truncated = False
        try:
            for p in base.rglob("*"):
                visited += 1
                if visited > _MAX_VISIT or time.monotonic() > deadline:
                    truncated = True
                    break
                if not p.is_file():
                    continue
                if kw in p.name.lower():
                    matches.append(p)
                    if len(matches) >= limit:
                        break
        except PermissionError as e:
            return f"错误：无权限扫描：{e}"
        except Exception as e:  # noqa: BLE001
            return f"错误：扫描失败：{e}"
        if not matches:
            if truncated:
                return (f"错误：在 {base} 扫描了 {visited} 个条目后就达到上限（已截断："
                        f"_MAX_VISIT={_MAX_VISIT} 或 {_TIME_BUDGET_S}s 时间预算），"
                        f"未找到文件名含「{keyword}」的文件（结果不完整，"
                        f"不代表真的没有）。建议指定更具体的 directory 缩小范围。")
            return f"在 {base} 未找到文件名含「{keyword}」的文件"
        lines = [f"找到 {len(matches)} 个匹配（根目录 {base}，最多 {limit}）："]
        for p in matches:
            try:
                size = p.stat().st_size
                size_str = _fmt_size(size)
            except OSError:
                size_str = "?"
            lines.append(f"  {p}  ({size_str})")
        if truncated:
            lines.append(f"（已截断：只扫描了前 {visited} 个条目就达到上限，结果可能不完整。"
                         f"建议指定更具体的 directory）")
        return "\n".join(lines)

    @tool(
        description="在指定目录（默认当前项目根）下递归按正则匹配文件内容，输出 file:行号:内容 形式。"
                    "沙箱 = 家目录 + 项目根；超过 2 MiB 的文件自动跳过。"
                    "适合按「符号 / 字符串 / 代码片段」定位文件，比逐个 read_file 快得多。",
        parameters={"type": "object",
                    "properties": {
                        "pattern": {"type": "string",
                                    "description": "正则表达式（Python re 语法）"},
                        "directory": {"type": "string",
                                      "description": "搜索目录，绝对路径或 ~/xxx，空则当前项目根"},
                        "include": {"type": "string",
                                    "description": "文件名 glob 过滤，如 *.py / *.txt；空表示所有"},
                        "max_results": {"type": "integer", "minimum": 1, "maximum": 1000,
                                        "description": "最多返回多少条匹配行"},
                        "case_insensitive": {"type": "boolean",
                                             "description": "是否大小写不敏感（默认 False）"},
                    },
                    "required": ["pattern"]},
    )
    def grep_files(pattern: str, directory: str = "", include: str = "",
                   max_results: int = 100, case_insensitive: bool = False) -> str:
        """按正则递归搜索文件内容。"""
        if not pattern or not pattern.strip():
            return "错误：pattern 不能为空"
        try:
            flags = re.MULTILINE
            if case_insensitive:
                flags |= re.IGNORECASE
            rx = re.compile(pattern, flags)
        except re.error as e:
            return f"错误：正则表达式非法：{e}"
        base = resolve_base(directory)
        if not _is_safe_path(base):
            return deny_outside(base)
        if not base.exists():
            return f"目录不存在：{base}"
        max_results = max(1, min(int(max_results if max_results else 100), 1000))

        hits: list[str] = []
        files_scanned = 0
        files_with_hit = 0
        truncated = False
        # 扫描是否被 _MAX_VISIT / 时间预算截断：由生成器共享写回（见 _iter_text_files）
        scan_state = {"visited": 0, "truncated": False}

        try:
            for p in _iter_text_files(base, include, scan_state):
                files_scanned += 1
                try:
                    # errors='replace' 防 latin-1 / gbk 编码文件名在桌面里误伤；
                    # grep 看的是内容，编码异常的文件可以整个跳过。
                    text = p.read_text(encoding="utf-8", errors="replace")
                except (OSError, UnicodeError):
                    continue
                matched_this_file = False
                for i, line in enumerate(text.splitlines(), start=1):
                    if rx.search(line):
                        hits.append(f"{p}:{i}:{line}")
                        matched_this_file = True
                        if len(hits) >= max_results:
                            truncated = True
                            break
                if matched_this_file:
                    files_with_hit += 1
                if truncated:
                    break
        except PermissionError as e:
            return f"错误：无权限扫描：{e}"
        except Exception as e:  # noqa: BLE001
            return f"错误：扫描失败：{e}"

        scan_truncated = scan_state["truncated"]
        if not hits:
            scope = f"包含「{include}」的文件" if include else "所有文件"
            if scan_truncated or truncated:
                return (f"错误：在 {base} 已扫描 {files_scanned} 个 {scope} 后就达到上限"
                        f"（已截断：_MAX_VISIT={_MAX_VISIT} 或 {_TIME_BUDGET_S}s 时间预算），"
                        f"未找到匹配「{pattern}」的内容（结果不完整，不代表真的没有）。"
                        f"建议指定更具体的 directory 或 include。")
            return f"在 {base} 的 {scope} 中未找到匹配「{pattern}」的内容"

        header = (f"找到 {len(hits)} 处匹配（涉及 {files_with_hit} 个文件，"
                  f"扫描 {files_scanned} 个，根目录 {base}）：")
        footer_parts = []
        if truncated:
            footer_parts.append(f"（已达 max_results={max_results} 上限，结果可能不完整，"
                                f"建议缩小 directory 或加 include 过滤）")
        if scan_truncated:
            footer_parts.append(f"（已截断：扫描达到 _MAX_VISIT={_MAX_VISIT} 或 "
                                f"{_TIME_BUDGET_S}s 时间上限，部分目录未遍历）")
        body = "\n".join(hits)
        if footer_parts:
            return f"{header}\n{body}\n" + "\n".join(footer_parts)
        return f"{header}\n{body}"

    reg.register(search_files)
    reg.register(grep_files)

    @tool(
        description="按 glob 路径模式（如 src/**/*.py）在指定目录下查找文件，按修改时间倒序。"
                    "默认根是当前项目根(cwd)；沙箱 = 家目录 + 项目根。"
                    "比 search_files 更精确（用模式而非子串）。",
        parameters={"type": "object",
                    "properties": {
                        "pattern": {"type": "string",
                                    "description": "glob 模式（支持 ** 递归，**/*.py 这种）"},
                        "directory": {"type": "string",
                                      "description": "搜索根目录，绝对路径或 ~/xxx；空则当前项目根"},
                        "max_results": {"type": "integer", "minimum": 1, "maximum": 2000,
                                        "description": "最多返回多少个文件"},
                        "include_dirs": {"type": "boolean",
                                         "description": "是否包含目录（默认仅文件）"},
                    },
                    "required": ["pattern"]},
    )
    def glob_files(pattern: str, directory: str = "", max_results: int = 200,
                   include_dirs: bool = False) -> str:
        """按 glob 模式递归匹配文件路径。"""
        if not pattern or not pattern.strip():
            return "错误：pattern 不能为空"
        base = resolve_base(directory)
        if not _is_safe_path(base):
            return deny_outside(base)
        if not base.exists():
            return f"目录不存在：{base}"
        max_results = max(1, min(int(max_results if max_results else 200), 2000))

        # glob 模式里用户写正斜杠很正常（"src/**/*.py"），但 pathlib 在 Windows 上
        # 严格按 OS 分隔符来；统一替换成 OS 的分隔符，行为可预测。
        import os as _os
        norm_pattern = pattern.replace("/", _os.sep)

        visited = 0
        deadline = time.monotonic() + _TIME_BUDGET_S
        truncated = False
        matches: list[tuple[Path, float]] = []
        try:
            for p in base.glob(norm_pattern):
                visited += 1
                if visited > _MAX_VISIT or time.monotonic() > deadline:
                    truncated = True
                    break
                if not include_dirs and not p.is_file():
                    continue
                try:
                    mtime = p.stat().st_mtime
                except OSError:
                    mtime = 0.0
                matches.append((p, mtime))
                if len(matches) >= max_results * 4:
                    # 多收一些再按 mtime 排序截断，避免「遍历到的第一个 pattern
                    # 命中都是旧文件、没截到的反而新」这种反直觉。
                    pass
        except (NotImplementedError, OSError) as e:
            return f"错误：glob 失败：{e}"
        except Exception as e:  # noqa: BLE001
            return f"错误：扫描失败：{e}"

        if not matches:
            if truncated:
                return (f"错误：在 {base} 用「{pattern}」扫描了 {visited} 个条目后就达到上限"
                        f"（已截断：_MAX_VISIT={_MAX_VISIT} 或 {_TIME_BUDGET_S}s 时间预算），"
                        f"未找到匹配文件（结果不完整，不代表真的没有）。"
                        f"建议指定更具体的 directory。")
            return f"在 {base} 用「{pattern}」未找到匹配文件"

        matches.sort(key=lambda t: t[1], reverse=True)  # mtime desc
        if len(matches) > max_results:
            truncated = True
            matches = matches[:max_results]

        lines = [f"找到 {len(matches)} 个匹配（根目录 {base}，按修改时间倒序，最多 {max_results}）："]
        for p, _ in matches:
            try:
                size = p.stat().st_size
                size_str = _fmt_size(size)
            except OSError:
                size_str = "?"
            kind = "/" if p.is_dir() else ""
            lines.append(f"  {p}{kind}  ({size_str})")
        if truncated:
            lines.append(f"（已截断：扫描/结果达到上限，部分匹配目录未遍历，建议缩小 directory）")
        return "\n".join(lines)

    reg.register(glob_files)


__all__ = ["register", "set_extra_safe_roots", "get_extra_safe_roots",
           "project_roots", "safe_roots", "default_root", "resolve_base",
           "describe_roots", "deny_outside"]