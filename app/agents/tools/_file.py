"""文件操作工具：list_desktop_files / read_text_file / read_file。

read_text_file: 沙箱内读纯文本。
read_file: 按扩展名分发到对应解析器（PDF / Word / Excel / CSV / 图片 OCR / md / html）。
"""
from __future__ import annotations

import logging
import os
import tempfile
import functools
import time
from filelock import FileLock, Timeout
from pathlib import Path

from ._core import ToolRegistry, is_under_any, resolved_path
from ._decorator import tool
from ._filesearch import project_roots, safe_roots

log = logging.getLogger(__name__)

_HOME = Path.home()
_MAX_BYTES = 8000   # 读文本的最大字符数


def _is_safe_path(p: Path) -> bool:
    """路径必须在「家目录 / 项目根(cwd) / 主程序追加根」之内。

    **白名单只有一份实现**（_filesearch.safe_roots）：以前 _file.py 只认
    _HOME，而 grep_files/search_files 认 [_HOME] + 项目根，于是同一个工具
    注册表里两套白名单——cwd=项目根时 read_file("README.md") 被拒。
    传自己的 _HOME 只是为了让测试能重定向它。

    用 relative_to 做路径语义比较，避免 str.startswith 的前缀绕过
    （C:\\Users\\alice-backup 不属于 C:\\Users\\alice）。
    """
    return is_under_any(p, safe_roots(_HOME))


def _deny_msg(p: Path) -> str:
    """越权拒绝文案：如实列出允许的根目录（模型据此换路径，而不是去猜）。"""
    roots = "、".join(str(r) for r in safe_roots(_HOME))
    return f"错误：安全策略拒绝，路径必须在允许的根目录下（{p}）；允许的根：{roots}"


def _resolution_roots() -> list[Path]:
    """相对路径的解析顺序：项目根(cwd) → 主程序追加根 → 家目录。"""
    roots: list[Path] = [r for r in project_roots()]
    roots.append(_HOME)
    return roots


def _resolve_user_path(raw: str) -> tuple[Path | None, list[Path]]:
    """把模型给的路径解析成绝对路径：相对路径**先按项目根(cwd)**再家目录。

    以前一律 Path(path).expanduser() + 「必须在主目录下」的校验：相对路径
    先被隐式按 cwd 解释（项目根下确实存在），又被白名单拦掉，模型只好去别处猜。

    Returns:
        (命中的路径, 试过的候选列表)；相对路径全都不存在时 (None, 候选列表)。
        绝对路径原样返回，存在性由调用方判（好让报错文案一致）。
    """
    raw = (raw or "").strip()
    if not raw:
        return None, []
    p = Path(raw).expanduser()
    if p.is_absolute():
        return p, [p]
    tried: list[Path] = []
    for root in _resolution_roots():
        cand = Path(root) / p
        tried.append(cand)
        try:
            if cand.exists():
                return cand, tried
        except OSError:  # pragma: no cover - 极端环境
            continue
    return None, tried


def _not_found_msg(raw: str, tried: list[Path]) -> str:
    """如实报「找不到」，并列出真的找过的位置。"""
    where = "、".join(str(t) for t in tried) or str(raw)
    return f"错误：文件不存在：{raw}（相对路径按顺序找过：{where}）"


# ---------------------------------------------------------------------------
# 文档检索 + 各格式解析器（module-level helpers,被 read_file 调用）
# ---------------------------------------------------------------------------

# 文档检索的有界配置：只扫常见文档目录，且检查文件数封顶。
# （原先对整个家目录 rglob，找不到时会扫完 AppData / 缓存 / venv，
# 在 CI runner 上表现为卡死、超时——3.11、3.12 假阳性的根因。）
_DOC_DIR_NAMES = ("Desktop", "Documents", "Downloads", "OneDrive")
_DOC_EXTS = (".md", ".txt", ".docx", ".pdf")
_SKIP_DIR_NAMES = frozenset({
    "appdata", "node_modules", ".git", "__pycache__",
    "site-packages", ".venv", "venv", "cache", "caches",
})
_SCAN_BUDGET = 2000
_SCAN_SECONDS = 8.0
_BUDGET_EXHAUSTED = object()


def _in_current_project(p: Path) -> bool:
    """p 是否在当前项目根（cwd / 追加根）内 —— 判断「这是不是当前项目的文件」。

    直接用 project_roots()，不要再用「项目根在不在家目录下」二次过滤：
    项目本身放在家目录里（如 C:/Users/x/proj）是很常见的情况，那样过滤会把
    自家文件误标成「别的项目的文件」。
    """
    return is_under_any(p, project_roots())


def _locate_doc(question: str) -> tuple[Path | None, list[Path]]:
    """按文件名关键词找文档：**先当前项目根，再家目录**，全程有界且如实回报。

    以前只扫家目录的 Desktop/Documents/...：cwd=项目根时要找的 README 根本不在
    扫描范围里，于是挑中家目录里**别的项目**的同名文档，再用别人的介绍回答
    「这个项目是干什么的」——全错，而且模型毫无察觉。

    预算按根目录独立计算：某个根扫不完（文件太多）只说明它没扫完，
    不能因此连家目录都不搜——否则项目根一有本地大目录（模型权重之类），
    「读我家里那个文件」永远找不到。扫不完的事实用 truncated 如实回报。

    Returns:
        (命中的文件, 实际搜过的根目录列表)。找不到时返回 (None, 搜过的根)，
        让调用方如实说「找不到 + 我找了哪儿」，而不是继续瞎猜。
    """
    kw = (question or "").strip().lower()
    if not kw:
        return None, []
    deadline = time.monotonic() + _SCAN_SECONDS
    budget = {"left": _SCAN_BUDGET}
    class SearchedRoots(list):
        truncated = False
    scanned = SearchedRoots()

    def _probe(dirpath: str, filenames) -> Path | None:
        """在一个目录的文件名里找关键词；预算耗尽返回 _BUDGET_EXHAUSTED。"""
        for fn in filenames:
            if not fn.lower().endswith(_DOC_EXTS):
                continue
            budget["left"] -= 1
            if kw in fn.lower():
                cand = Path(dirpath) / fn
                if cand.is_file():
                    return cand
            if budget["left"] <= 0:
                return _BUDGET_EXHAUSTED
        return None

    def _walk(root: Path) -> Path | None:
        from app.core.file_scan import walk, SKIP_DIRS
        state = {}
        budget["left"] = _SCAN_BUDGET
        for candidate in walk(root, state, max_entries=budget["left"],
                              seconds=max(0.5, deadline - time.monotonic()),
                              skip_dirs=SKIP_DIRS | _SKIP_DIR_NAMES):
            if candidate.is_file():
                hit = _probe(str(candidate.parent), [candidate.name])
                if hit is not None:
                    return hit
        budget["left"] -= state["visited"]
        if state["truncated"]:
            return _BUDGET_EXHAUSTED
        return None

    # 当前项目根（cwd / 主程序追加的项目目录）——先找自己的项目
    for root in project_roots():
        try:
            exists = Path(root).is_dir()
        except OSError:
            exists = False
        if not exists:
            continue
        scanned.append(Path(root))
        hit = _walk(Path(root))
        if hit is _BUDGET_EXHAUSTED:
            scanned.truncated = True
            continue
        if hit is not None:
            return hit, scanned

    # 家目录顶层（只看文件，不递归）
    scanned.append(_HOME)
    try:
        budget["left"] = _SCAN_BUDGET
        top_files = [n for n in os.listdir(_HOME) if os.path.isfile(_HOME / n)]
        hit = _probe(str(_HOME), top_files)
        if hit is _BUDGET_EXHAUSTED:
            scanned.truncated = True
        elif hit is not None:
            return hit, scanned
    except OSError:
        pass

    # 常见文档目录递归（剪枝 + 预算）
    seen: set[str] = set()
    for name in _DOC_DIR_NAMES:
        d = _HOME / name
        if not d.is_dir():
            continue
        key = os.path.normcase(os.path.abspath(d))
        if key in seen:
            continue
        seen.add(key)
        scanned.append(d)
        hit = _walk(d)
        if hit is _BUDGET_EXHAUSTED:
            scanned.truncated = True
            continue
        if hit is not None:
            return hit, scanned
    return None, scanned


def _read_pdf(p: Path) -> str:
    try:
        from pypdf import PdfReader
    except ImportError:
        return "错误：PDF 解析失败：未安装 pypdf（pip install pypdf）"
    try:
        reader = PdfReader(str(p))
        text = "\n\n".join(page.extract_text() or "" for page in reader.pages)
    except Exception as e:  # noqa: BLE001
        return f"错误：PDF 解析失败：{e}"
    if not text.strip():
        return "错误：PDF 内容为空（可能扫描版无 OCR 层）"
    if len(text) > _MAX_BYTES:
        text = text[:_MAX_BYTES] + f"\n\n... (截断，原文 {len(text)} 字符)"
    return text


def _read_docx(p: Path) -> str:
    try:
        import docx
    except ImportError:
        return "错误：DOCX 解析失败：未安装 python-docx（pip install python-docx）"
    try:
        d = docx.Document(str(p))
        text = "\n\n".join(par.text for par in d.paragraphs)
    except Exception as e:  # noqa: BLE001
        return f"错误：DOCX 解析失败：{e}"
    if not text.strip():
        return "错误：DOCX 内容为空"
    if len(text) > _MAX_BYTES:
        text = text[:_MAX_BYTES] + f"\n\n... (截断)"
    return text


def _read_xlsx(p: Path) -> str:
    try:
        import openpyxl
    except ImportError:
        return "错误：XLSX 解析失败：未安装 openpyxl（pip install openpyxl）"
    try:
        wb = openpyxl.load_workbook(str(p), read_only=True, data_only=True)
        lines = [f"# Sheet: {wb.sheetnames}"]
        for sheet_name in wb.sheetnames[:5]:
            ws = wb[sheet_name]
            lines.append(f"\n## {sheet_name}")
            for i, row in enumerate(ws.iter_rows(values_only=True), 1):
                if i > 50:
                    lines.append("... (截断，前 50 行)")
                    break
                # 把 None 替换为 ""
                lines.append(" | ".join(str(c) if c is not None else "" for c in row[:20]))
    except Exception as e:  # noqa: BLE001
        return f"错误：XLSX 解析失败：{e}"
    return "\n".join(lines)


def _read_csv(p: Path) -> str:
    import csv
    try:
        with open(p, "r", encoding="utf-8", errors="replace", newline="") as f:
            lines = []
            reader = csv.reader(f)
            for i, row in enumerate(reader, 1):
                if i > 200:
                    lines.append("... (截断，前 200 行)")
                    break
                lines.append(" | ".join(str(c) for c in row))
    except Exception as e:  # noqa: BLE001
        return f"错误：CSV 解析失败：{e}"
    return "\n".join(lines) or "(空)"


def _read_image_ocr(p: Path) -> str:
    """复用 _ocr 工具的实现。"""
    from app.agents.tools._ocr import _ocr_simple
    return _ocr_simple(str(p))


def _read_html(p: Path) -> str:
    try:
        from bs4 import BeautifulSoup
        raw = p.read_text(encoding="utf-8", errors="replace")
        soup = BeautifulSoup(raw, "html.parser")
        text = soup.get_text(separator="\n", strip=True)
    except ImportError:
        return "HTML 解析失败：未安装 bs4（pip install beautifulsoup4）"
    except Exception as e:  # noqa: BLE001
        return f"HTML 解析失败：{e}"
    if len(text) > _MAX_BYTES:
        return text[:_MAX_BYTES] + f"\n\n... (截断)"
    return text


def _read_plain(p: Path) -> str:
    try:
        with p.open(encoding="utf-8", errors="replace") as stream:
            raw = stream.read(_MAX_BYTES + 1)
    except Exception as e:  # noqa: BLE001
        return f"错误：读取失败：{e}"
    if len(raw) > _MAX_BYTES:
        return raw[:_MAX_BYTES] + f"\n\n... (截断)"
    return raw


# ---------------------------------------------------------------------------
# 工具定义
# ---------------------------------------------------------------------------

@tool(
    description="列出桌面上的文件和文件夹。",
    parameters={"type": "object", "properties": {}},
)
def list_desktop_files() -> str:
    """列出桌面文件（仅沙箱内）。"""
    desktop = Path(os.path.join(os.environ.get("USERPROFILE", ""), "Desktop"))
    if not desktop.is_dir():
        desktop = _HOME / "Desktop"
    if not desktop.is_dir():
        return "错误：找不到桌面目录"
    files = sorted(desktop.iterdir(), key=lambda p: p.name)
    if not files:
        return "桌面是空的"
    lines = [f"{'[目录]' if p.is_dir() else '[文件]'} {p.name}" for p in files[:50]]
    total = len(files)
    if total > 50:
        lines.append(f"... 还有 {total - 50} 个文件")
    return f"桌面共 {total} 个文件：\n" + "\n".join(lines)


@tool(
    description="读取纯文本文件（txt / json / yaml 等）。沙箱 = 家目录 + 当前项目根；"
                "相对路径优先按项目根(cwd)解析。"
                "超过 1MB 自动拒绝；超过 max_chars（默认 8000）会截断。",
    parameters={"type": "object",
                "properties": {
                    "path": {"type": "string",
                             "description": "文件路径，绝对路径或项目内相对路径"},
                    "max_chars": {"type": "integer", "minimum": 200, "maximum": 50000,
                                  "description": "最大返回字符数"},
                },
                "required": ["path"]},
        strict_args=False,
)
def read_text_file(path: str, max_chars: int = _MAX_BYTES) -> str:
    """读取文本文件（沙箱内，最多 max_chars 字符，默认 8000）。"""
    if not path or not path.strip():
        return "错误：path 不能为空"
    p, tried = _resolve_user_path(path)
    if p is None:
        return _not_found_msg(path, tried)
    if not p.exists():
        return f"错误：文件不存在：{p}"
    if not p.is_file():
        return f"错误：不是文件：{p}"
    if not _is_safe_path(p):
        return _deny_msg(p)
    if p.stat().st_size > 1024 * 1024:    # 1 MB
        return f"错误：文件太大（>{1} MB），用 read_file 走专门解析器"
    try:
        raw = p.read_text(encoding="utf-8", errors="replace")
        cap = max(200, min(int(max_chars if max_chars else _MAX_BYTES), 50000))
        if len(raw) > cap:
            return raw[:cap] + f"\n\n... (截断，原文 {len(raw)} 字符)"
        return raw
    except Exception as e:  # noqa: BLE001
        log.exception("read_text_file failed")
        return f"错误：读取失败：{e}"


@tool(
    description="按扩展名分发解析：PDF / Word(docx) / Excel(xlsx) / CSV / "
                "图片 OCR / Markdown / HTML / 纯文本。沙箱 = 家目录 + 当前项目根。"
                "相对路径优先按项目根(cwd)解析。path 可为空——空则用 question "
                "先在本项目、再在家目录按文件名搜 .md/.txt（跨项目命中会明确标注）。",
    parameters={"type": "object",
                "properties": {
                    "path": {"type": "string",
                             "description": "文件路径，绝对路径或项目内相对路径；空则用 question 搜"},
                    "question": {"type": "string",
                                 "description": "用文件名关键词搜（path 为空时生效）"},
                }},
)
def read_file(path: str = "", question: str = "") -> str:
    """按扩展名分发解析：PDF / Word / Excel / CSV / 图片 OCR / html / md。

    path 为空则先在本项目根、再在家目录用 question 搜（仅 .md/.txt/.docx/.pdf）。
    找不到就如实说找不到 + 列出搜过的根目录；跨项目命中会显式标注。
    沙箱内。
    """
    note = ""
    if not path or not path.strip():
        if not (question or "").strip():
            return "错误：path 不能为空"
        found, scanned = _locate_doc(question)
        if found is None:
            where = "\n".join(f"  - {r}" for r in scanned) or "  （没有可用的根目录）"
            if getattr(scanned, "truncated", False):
                where += "\n尚未搜索完：遍历预算耗尽或已取消，不代表其他目录没有匹配。"
            return (f"错误：未找到文件名含「{question}」的文档。"
                    f"实际找过这些根目录：\n{where}\n"
                    f"可以直接给我绝对路径，或用 search_files / glob_files 指定目录再找。")
        if not _in_current_project(found):
            note = (f"[注意] 这不是当前项目的文件：{found} 在家目录里，"
                    f"不属于当前项目根 {Path.cwd()}。"
                    f"下面的内容是**别的项目**的，不要拿它回答「当前项目是什么」。\n\n")
        if getattr(scanned, "truncated", False):
            note += ("[注意] 有目录没扫完（文件太多超预算），"
                     "可能还有同名文件没被看到。\n\n")
        path = str(found)
    p, tried = _resolve_user_path(path)
    if p is None:
        return _not_found_msg(path, tried)
    if not p.exists():
        return f"错误：文件不存在：{p}"
    if not p.is_file():
        return f"错误：不是文件：{p}"
    if not _is_safe_path(p):
        return _deny_msg(p)
    ext = p.suffix.lower()
    if p.stat().st_size > 20 * 1024 * 1024:
        return "错误：文件超过 20 MB，请拆分后读取"
    try:
        if ext == ".pdf":
            return note + _read_pdf(p)
        if ext in (".docx", ".doc"):
            return note + _read_docx(p)
        if ext in (".xlsx", ".xls"):
            return note + _read_xlsx(p)
        if ext == ".csv":
            return note + _read_csv(p)
        if ext in (".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp"):
            return note + _read_image_ocr(p)
        if ext in (".html", ".htm"):
            return note + _read_html(p)
        if ext in (".md", ".markdown", ".txt", ".json", ".yaml", ".yml", ".tsv"):
            return note + _read_plain(p)
        return note + f"错误：暂不支持该格式（{ext}）。已知：txt/md/pdf/docx/xlsx/csv/图片/HTML"
    except Exception as e:  # noqa: BLE001
        log.exception("read_file failed for %s", p)
        return f"错误：读取失败：{e}"


# ---------------------------------------------------------------------------
# 文件编辑:edit_file / multi_edit
# 跟 read_* 共享沙箱(_is_safe_path)
# ---------------------------------------------------------------------------


def _locked_edit(fn):
    """所有编辑入口共用规范化路径锁，覆盖完整读取、校验和写入。"""
    @functools.wraps(fn)
    def locked(path, *args, **kwargs):
        p, _ = _resolve_user_path(path)
        if p is None or not p.is_file() or not _is_safe_path(p):
            return fn(path, *args, **kwargs)
        canonical = os.path.normcase(str(p.resolve()))
        try:
            with FileLock(canonical + ".pet-edit.lock", timeout=10):
                return fn(canonical, *args, **kwargs)
        except (Timeout, OSError) as error:
            return f"错误：无法取得文件编辑锁：{error}"
    return locked


def _atomic_write_text(path: Path, text: str) -> None:
    """通过同目录的独占临时文件原子替换目标。"""
    descriptor, temporary = tempfile.mkstemp(prefix=".edit-", dir=str(path.parent))
    tmp = Path(temporary)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(tmp, path.stat().st_mode)
        os.replace(tmp, path)
    except Exception:
        # 失败时清掉临时文件,避免污染目录
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        raise


def _make_diff(path: str, before: str, after: str) -> str:
    """生成 unified diff 供 dry_run / 错误回退展示。"""
    import difflib
    diff = difflib.unified_diff(
        before.splitlines(keepends=True),
        after.splitlines(keepends=True),
        fromfile=f"a/{path}",
        tofile=f"b/{path}",
        n=2,
    )
    return "".join(diff)


@tool(
    description=(
        "精确替换文件中的字符串(原子写)。old_string 默认必须唯一匹配(防误伤);\n"
        "要全部替换传 replace_all=True。dry_run=True 时只返回 diff,不写盘。\n"
        "沙箱 = 家目录 + 当前项目根(cwd);失败时返回清晰错误文案。"
    ),
    parameters={
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "文件绝对路径"},
            "old_string": {"type": "string", "description": "要替换的原内容(精确匹配)"},
            "new_string": {"type": "string", "description": "替换后的内容"},
            "replace_all": {
                "type": "boolean",
                "description": "True = 替换所有匹配(默认 False,要求唯一)",
            },
            "dry_run": {
                "type": "boolean",
                "description": "True = 只看 diff,不写盘(默认 False)",
            },
        },
        "required": ["path", "old_string", "new_string"],
    },
)
@_locked_edit
def edit_file(path: str, old_string: str, new_string: str,
              replace_all: bool = False, dry_run: bool = False) -> str:
    """精确替换文件中的字符串。

    行为:
      - 默认要求 old_string 唯一匹配(避免误伤) → 不唯一时返回错误并指出次数
      - replace_all=True 时全部替换,返回实际替换次数
      - dry_run=True 时只生成 diff,不写盘
      - 写盘走临时文件 + rename 原子操作
      - 沙箱:_is_safe_path(家目录 + 项目根),两者之外直接拒
    """
    if not path or not path.strip():
        return "错误：path 不能为空"
    if not old_string:
        return "错误：old_string 不能为空(空字符串会匹配所有位置,易误伤)"
    p, tried = _resolve_user_path(path)
    if p is None:
        return _not_found_msg(path, tried)
    if not p.exists():
        return f"错误：文件不存在：{p}"
    if not p.is_file():
        return f"错误：不是文件：{p}"
    if not _is_safe_path(p):
        return _deny_msg(p)
    try:
        before = p.read_text(encoding="utf-8")
    except Exception as e:  # noqa: BLE001
        return f"错误：读取失败：{e}"
    count = before.count(old_string)
    if count == 0:
        return f"错误：old_string 在文件中未找到({p});请确认内容精确(包含空白/换行)"
    if not replace_all and count > 1:
        return (f"错误：old_string 在文件中匹配 {count} 次,为防误伤默认拒绝替换。"
                f"加 replace_all=True 可强制全部替换,或用 multi_edit 一次性精确处理多个匹配。")
    after = before.replace(old_string, new_string) if replace_all else before.replace(old_string, new_string, 1)
    if before == after:
        return f"错误：替换前后内容相同,没真改什么({p})"
    if dry_run:
        return f"[dry_run] 不会写盘,只是预览 diff:\n{_make_diff(str(p), before, after)}"
    try:
        from app.core.persistence.recovery import backup_file
        backup = backup_file(p)
        _atomic_write_text(p, after)
    except Exception as e:  # noqa: BLE001
        log.exception("edit_file write failed: %s", p)
        return f"错误：写盘失败：{e}"
    actual = count if replace_all else 1
    return f"已修改 {p}(替换 {actual} 处)；恢复副本：{backup}（复制回原路径可恢复）\n{_make_diff(str(p), before, after)}"


@tool(
    description=(
        "对同一文件做多次精确替换,事务式(全成功或全失败,任一错就回滚)。\n"
        "edits 是 list[dict],每个 dict 包含 path(可选,默认沿用顶层 path)、old_string、new_string、replace_all(可选)。\n"
        "dry_run=True 时只生成最终 diff,不写盘。"
    ),
    parameters={
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "文件绝对路径(所有 edits 默认作用此文件)"},
            "edits": {
                "type": "array",
                "description": "edit 列表,每个 dict 含 old_string + new_string + 可选 replace_all",
                "items": {
                    "type": "object",
                    "properties": {
                        "old_string": {"type": "string"},
                        "new_string": {"type": "string"},
                        "replace_all": {"type": "boolean"},
                    },
                    "required": ["old_string", "new_string"],
                },
            },
            "dry_run": {"type": "boolean", "description": "True = 只看 diff,不写盘"},
        },
        "required": ["path", "edits"],
    },
)
@_locked_edit
def multi_edit(path: str, edits: list, dry_run: bool = False) -> str:
    """对同一文件做多次精确替换(事务式)。

    每个 edit 的 old_string 默认必须唯一;replace_all=True 时全部替换。
    任一 edit 校验失败 → 全部回滚(实际是 dry_run 预校验全部通过后才真改)。
    """
    if not path or not path.strip():
        return "错误：path 不能为空"
    if not edits:
        return "错误：edits 不能为空"
    p, tried = _resolve_user_path(path)
    if p is None:
        return _not_found_msg(path, tried)
    if not p.exists():
        return f"错误：文件不存在：{p}"
    if not p.is_file():
        return f"错误：不是文件：{p}"
    if not _is_safe_path(p):
        return _deny_msg(p)
    try:
        before = p.read_text(encoding="utf-8")
    except Exception as e:  # noqa: BLE001
        return f"错误：读取失败：{e}"
    # 在副本上校验全部替换，失败时保持原文件。
    working = before
    applied: list[tuple[int, str, str, str]] = []  # (count, old, new, kind)
    for i, e in enumerate(edits):
        if not isinstance(e, dict):
            return f"错误：edits[{i}] 不是 dict"
        old_s = e.get("old_string", "")
        new_s = e.get("new_string", "")
        repl_all = bool(e.get("replace_all", False))
        if not old_s:
            return f"错误：edits[{i}].old_string 不能为空"
        c = working.count(old_s)
        if c == 0:
            return f"错误：edits[{i}] old_string 在文件中未找到(可能前面的 edit 已改变行号/上下文)"
        if not repl_all and c > 1:
            return f"错误：edits[{i}] old_string 匹配 {c} 次,需要唯一(传 replace_all=True 或加更多上下文)"
        working = working.replace(old_s, new_s) if repl_all else working.replace(old_s, new_s, 1)
        applied.append((c if repl_all else 1, old_s, new_s, "all" if repl_all else "once"))
    if working == before:
        return "错误：所有 edits 应用后内容未变(等于 noop)"
    if dry_run:
        return f"[dry_run] 不会写盘,只是预览 diff:\n{_make_diff(str(p), before, working)}"
    try:
        from app.core.persistence.recovery import backup_file
        backup = backup_file(p)
        _atomic_write_text(p, working)
    except Exception as e:  # noqa: BLE001
        log.exception("multi_edit write failed: %s", p)
        return f"错误：写盘失败：{e}"
    # 2026-10-15 修复：把 per-edit 摘要 + 协议分隔符放到 diff 之前,
    # 让模型「一眼就能看到」改了几处、每处改了什么。模型容易在「总结」时
    # 漏掉 diff 内容,把 per-edit 列表前置能强制它逐条复述。
    per_edit_lines = [
        f"  [编辑 #{i}] {'replace_all' if kind == 'all' else 'once'}(替换 {cnt} 处): {old!r} → {new!r}"
        for i, (cnt, old, new, kind) in enumerate(applied)
    ]
    summary_header = (
        f"已批量修改 {p},共 {len(applied)} 处替换:\n"
        + "\n".join(per_edit_lines)
        + "\n[--- diff ---]"
    )
    return f"{summary_header}\n恢复副本：{backup}（复制回原路径可恢复）\n{_make_diff(str(p), before, working)}"


@tool(
    description=("新建 UTF-8 文本文件（代码、配置、文档等），自动创建父目录。"
                 "必须给绝对路径，限家目录和已允许项目根，最多 256 KiB。"
                 "文件已存在时拒绝覆盖；修改已有文件使用 edit_file / multi_edit。"),
    parameters={"type": "object", "properties": {
        "path": {"type": "string", "description": "新文件的绝对路径"},
        "content": {"type": "string", "description": "完整 UTF-8 文本内容"},
    }, "required": ["path", "content"], "additionalProperties": False},
)
def create_file(path: str, content: str) -> str:
    """以排他创建方式发布完整文件，不覆盖已有文件或链接。"""
    if not path.strip() or not Path(path).expanduser().is_absolute():
        return "错误：新建文件必须提供绝对路径"
    if len(content.encode("utf-8")) > 256 * 1024 or "\x00" in content:
        return "错误：内容必须是不含 NUL 的文本，且不能超过 256 KiB"
    temp = None
    try:
        p = Path(path).expanduser()
        if not _is_safe_path(p):
            return _deny_msg(p)
        # resolve 前后都校验；已有的符号链接（包括悬空链接）不视为可写新文件。
        if p.exists() or p.is_symlink():
            return f"错误：文件已存在，不会覆盖：{p}；请用 edit_file 修改"
        p = resolved_path(p)
        p.parent.mkdir(parents=True, exist_ok=True)
        if not _is_safe_path(p):
            return _deny_msg(p)
        fd, name = tempfile.mkstemp(prefix=".pet-create-", dir=p.parent)
        temp = Path(name)
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        # 同目录硬链接原子发布，目标存在时失败（os.replace 会覆盖）。
        os.link(temp, p)
        return f"已新建 {p}（UTF-8，{len(content.encode('utf-8'))} 字节）"
    except (OSError, ValueError) as exc:
        return f"错误：新建文件失败：{exc}"
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def register(reg: ToolRegistry) -> None:
    """注册文件类工具。"""
    reg.register(list_desktop_files)
    reg.register(read_text_file)
    reg.register(read_file)
    reg.register(edit_file)
    reg.register(multi_edit)
    reg.register(create_file)


__all__ = ["register"]
