"""文件类工具「白名单/根目录」一致性回归测试。

背景（信任级 bug）：同一个注册表里有两套白名单——
  · _file.py 只认家目录；
  · _filesearch.py 认 [_HOME] + 项目根/追加根。
于是 cwd=项目根时 read_file({path:"README.md"}) 被「安全策略拒绝」，
模型只好走兜底 _locate_doc() 去扫家目录，挑中**别的项目**的同名 README，
再用别人的介绍自信地回答「这个项目是干什么的」——全错。

本文件锁住：
  1. 两处白名单是同一套（家目录 + 项目根/cwd + 追加根）；
  2. 相对路径优先按项目根解析，不再默认家目录；
  3. 兜底检索先找本项目；跨项目命中必须显式标注；找不到就如实说找不到；
  4. 检索默认根 = cwd；扫到上限要说「已截断」，不给假结论。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from app.engine.tools import _file
from app.engine.tools import _filesearch


# ---------------------------------------------------------------------------
# 1) 同一套白名单
# ---------------------------------------------------------------------------

def test_file_and_filesearch_share_one_whitelist(tmp_path, monkeypatch):
    """同样一组路径，_file 与 _filesearch 的判定必须完全一致。"""
    home = tmp_path / "home"
    proj = tmp_path / "proj"
    outside = tmp_path / "elsewhere"
    for d in (home, proj, outside):
        d.mkdir()
    (home / "in_home.txt").write_text("x", encoding="utf-8")
    (proj / "in_proj.txt").write_text("x", encoding="utf-8")
    (outside / "secret.txt").write_text("x", encoding="utf-8")

    monkeypatch.setattr(_file, "_HOME", home)
    monkeypatch.setattr(_filesearch, "_HOME", home)
    monkeypatch.chdir(proj)
    _filesearch.set_extra_safe_roots([])

    same = [
        home / "in_home.txt",        # 家目录：原来只有它被认
        proj / "in_proj.txt",        # 项目根(cwd)：原来 _file 拒
        outside / "secret.txt",      # 沙箱外：两边都必须拒
        Path("C:/Windows/System32"), # 系统目录：两边都必须拒
    ]
    for p in same:
        assert _file._is_safe_path(p) == _filesearch._is_safe_path(p), p
    assert _file._is_safe_path(proj / "in_proj.txt") is True
    assert _file._is_safe_path(outside / "secret.txt") is False


def test_extra_safe_roots_also_reach_file_tools(tmp_path, monkeypatch):
    """set_extra_safe_roots() 追加的根，read_file 也要认（不再只对检索生效）。"""
    home = tmp_path / "home"
    home.mkdir()
    proj = tmp_path / "proj"
    proj.mkdir()
    extra = tmp_path / "extra"
    extra.mkdir()
    (extra / "doc.md").write_text("# extra doc\n", encoding="utf-8")

    monkeypatch.setattr(_file, "_HOME", home)
    monkeypatch.setattr(_filesearch, "_HOME", home)
    monkeypatch.chdir(proj)
    _filesearch.set_extra_safe_roots([str(extra)])
    try:
        from app.engine.tools._core import ToolRegistry
        reg = ToolRegistry()
        _file.register(reg)
        out = reg.get("read_file").fn(path=str(extra / "doc.md"))
        assert "extra doc" in out, out
    finally:
        _filesearch.set_extra_safe_roots([])


# ---------------------------------------------------------------------------
# 2) 相对路径优先按项目根解析
# ---------------------------------------------------------------------------

@pytest.fixture
def project(tmp_path, monkeypatch):
    """一个「项目根」：cwd 指过去，家目录另置（不含项目文件）。"""
    home = tmp_path / "home"
    home.mkdir()
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "README.md").write_text("# 真·本项目\n\n这是本项目的说明。\n",
                                    encoding="utf-8")
    (proj / "notes.txt").write_text("project notes\n", encoding="utf-8")
    monkeypatch.setattr(_file, "_HOME", home)
    monkeypatch.setattr(_filesearch, "_HOME", home)
    monkeypatch.chdir(proj)
    _filesearch.set_extra_safe_roots([])
    return proj


def _read_file_fn():
    from app.engine.tools._core import ToolRegistry
    reg = ToolRegistry()
    _file.register(reg)
    return reg.get("read_file").fn


def _read_text_fn():
    from app.engine.tools._core import ToolRegistry
    reg = ToolRegistry()
    _file.register(reg)
    return reg.get("read_text_file").fn


def test_read_file_relative_path_uses_cwd(project):
    """回归主问题：read_file({path:"README.md"}) 必须读当前项目的 README。"""
    out = _read_file_fn()(path="README.md")
    assert "真·本项目" in out, out
    assert "安全策略拒绝" not in out


def test_read_text_file_relative_path_uses_cwd(project):
    out = _read_text_fn()(path="notes.txt")
    assert "project notes" in out


def test_relative_missing_file_lists_candidates(project):
    """相对路径找不到时，如实列出「按顺序找过哪儿」，而不是糊一个路径。"""
    out = _read_text_fn()(path="no_such_file_zzz.txt")
    assert "文件不存在" in out
    assert "找过" in out and str(project) in out


def test_relative_escape_is_still_rejected(tmp_path, monkeypatch):
    """相对路径里的 .. 越界仍要拒（不能因为「相对路径按 cwd 解析」就放行）。"""
    home = tmp_path / "home"
    home.mkdir()
    proj = tmp_path / "proj"
    proj.mkdir()
    (tmp_path / "secret.txt").write_text("TOP SECRET", encoding="utf-8")

    monkeypatch.setattr(_file, "_HOME", home)
    monkeypatch.setattr(_filesearch, "_HOME", home)
    monkeypatch.chdir(proj)
    _filesearch.set_extra_safe_roots([])

    out = _read_text_fn()(path="../secret.txt")
    assert "TOP SECRET" not in out
    assert "安全" in out or "拒绝" in out, out


def test_system_dir_still_rejected(project):
    out = _read_file_fn()(path="C:/Windows/System32/drivers/etc/hosts")
    assert "安全策略拒绝" in out
    assert "C:" in out


# ---------------------------------------------------------------------------
# 3) 兜底检索：先本项目，跨项目要标注，找不到要如实说
# ---------------------------------------------------------------------------

def test_locate_doc_prefers_current_project(project):
    """项目根里就有同名文档时，不该跑去家目录找别人的。"""
    found, scanned = _file._locate_doc("readme")
    assert found is not None
    assert found.name.lower() == "readme.md"
    assert found.parent == project
    assert project in scanned


def test_locate_doc_labels_cross_project_hit(tmp_path, monkeypatch):
    """只在**别的项目/家目录**里命中时，必须显式标注「这不是当前项目的文件」。"""
    home = tmp_path / "home"
    other = home / "Desktop" / "别的项目"
    other.mkdir(parents=True)
    (other / "README_freeworld3d_test.md").write_text(
        "# 自由世界 3D\n\n这是**别的项目**的介绍。\n", encoding="utf-8")
    proj = tmp_path / "proj"
    proj.mkdir()

    monkeypatch.setattr(_file, "_HOME", home)
    monkeypatch.setattr(_filesearch, "_HOME", home)
    monkeypatch.chdir(proj)
    _filesearch.set_extra_safe_roots([])

    out = _read_file_fn()(path="", question="freeworld3d_test")
    assert "这是**别的项目**的介绍" in out, out      # 内容确实读到了
    assert "这不是当前项目的文件" in out, out        # 但必须被标注成别人的文件
    assert "不要拿它回答" in out, out


def test_locate_doc_miss_reports_scanned_roots(project):
    """找不到就如实说找不到，并列出真的搜过的根目录。"""
    out = _read_file_fn()(path="", question="zzz_no_such_doc_zzz")
    assert "未找到" in out
    assert "找过" in out
    assert str(project) in out, "必须告诉模型它实际搜过哪些根"


def test_locate_doc_returns_scanned_roots(project):
    found, scanned = _file._locate_doc("zzz_no_such_doc_zzz")
    assert found is None
    assert project in scanned
    assert _file._HOME in scanned


# ---------------------------------------------------------------------------
# 4) 检索默认根 = cwd，且截断要如实报告
# ---------------------------------------------------------------------------

def test_search_files_default_root_is_cwd(project):
    from app.engine.tools._core import ToolRegistry
    reg = ToolRegistry()
    _filesearch.register(reg)
    out = reg.get("search_files").fn(keyword="notes")
    assert "notes.txt" in out, out


def test_home_desktop_only_when_explicit(tmp_path, monkeypatch):
    """家目录桌面**只在显式指定**时才用（旧行为是默认根）。"""
    home = tmp_path / "home"
    (home / "Desktop").mkdir(parents=True)
    (home / "Desktop" / "desk_notes.txt").write_text("x", encoding="utf-8")
    proj = tmp_path / "proj"
    proj.mkdir()

    monkeypatch.setattr(_filesearch, "_HOME", home)
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.chdir(proj)
    _filesearch.set_extra_safe_roots([])

    from app.engine.tools._core import ToolRegistry
    reg = ToolRegistry()
    _filesearch.register(reg)
    fn = reg.get("search_files").fn
    # 默认根是项目根：桌面上的文件看不见（命中与否看有没有真的列出这个文件）
    assert "desk_notes.txt" not in fn(keyword="desk_notes")
    # 显式指定才用
    assert "desk_notes.txt" in fn(keyword="desk_notes", directory="~/Desktop")


def test_grep_truncation_is_reported_not_concluded(tmp_path, monkeypatch):
    """扫到 _MAX_VISIT 上限时要明说「已截断」，不许宣布「未找到」这种结论。"""
    home = tmp_path / "home"
    home.mkdir()
    proj = tmp_path / "proj"
    proj.mkdir()
    # 目标 token 放在**扫描不到**的文件里（排序后靠后），确保真的被截断
    for i in range(40):
        (proj / f"f{i:02d}.txt").write_text("irrelevant\n", encoding="utf-8")
    (proj / "f99_target.txt").write_text("NEEDLE_IN_LAST_FILE\n", encoding="utf-8")

    monkeypatch.setattr(_filesearch, "_HOME", home)
    monkeypatch.chdir(proj)
    _filesearch.set_extra_safe_roots([])
    monkeypatch.setattr(_filesearch, "_MAX_VISIT", 5)

    from app.engine.tools._core import ToolRegistry
    reg = ToolRegistry()
    _filesearch.register(reg)
    out = reg.get("grep_files").fn(pattern="NEEDLE_IN_LAST_FILE")
    assert "已截断" in out, out
    # 关键：不能变成一句「没有」的结论，必须带上「结果不完整」的免责说明
    assert "不代表真的没有" in out, out
    assert "时间预算" in out or "_MAX_VISIT" in out, out


def test_grep_truncation_footer_when_hits_found(tmp_path, monkeypatch):
    """有命中但扫描被截断时，脚注也要说清楚。"""
    home = tmp_path / "home"
    home.mkdir()
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "a_hit.txt").write_text("NEEDLE_EARLY\n", encoding="utf-8")
    for i in range(40):
        (proj / f"z{i:02d}.txt").write_text("irrelevant\n", encoding="utf-8")

    monkeypatch.setattr(_filesearch, "_HOME", home)
    monkeypatch.chdir(proj)
    _filesearch.set_extra_safe_roots([])
    monkeypatch.setattr(_filesearch, "_MAX_VISIT", 5)

    from app.engine.tools._core import ToolRegistry
    reg = ToolRegistry()
    _filesearch.register(reg)
    out = reg.get("grep_files").fn(pattern="NEEDLE_EARLY")
    assert "a_hit.txt" in out
    assert "已截断" in out, out
