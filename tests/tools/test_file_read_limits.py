"""文件工具在读取和输出时均应有界，MCP 失败须保留错误状态。"""
from io import StringIO
from pathlib import Path

import pytest

from app.agents.tools import _file
from app.infra.mcp.filesystem_server import handle_call


def test_plain_reader_requests_only_visible_content(monkeypatch):
    sizes = []

    class LimitedStream(StringIO):
        def read(self, size=-1):
            sizes.append(size)
            return super().read(size)

    monkeypatch.setattr(Path, "open", lambda *args, **kwargs: LimitedStream("猫" * 12000))
    result = _file._read_plain(Path("sample.md"))
    assert sizes == [_file._MAX_BYTES + 1]
    assert result.count("猫") == _file._MAX_BYTES
    assert "截断" in result


def test_oversized_document_is_rejected_before_reading(tmp_path, monkeypatch):
    monkeypatch.setattr(_file, "_HOME", tmp_path)
    path = tmp_path / "large.html"
    with path.open("wb") as stream:
        stream.truncate(20 * 1024 * 1024 + 1)
    assert "超过 20 MB" in _file.read_file(str(path))


def test_mcp_reader_bounds_stream_read(tmp_path, monkeypatch):
    path = tmp_path / "large.txt"
    path.write_text("placeholder", encoding="utf-8")
    sizes = []

    class LimitedStream(StringIO):
        def read(self, size=-1):
            sizes.append(size)
            return super().read(size)

    monkeypatch.setattr(Path, "open", lambda *args, **kwargs: LimitedStream("猫" * 12000))
    result = handle_call("fs_read_file", {"path": str(path)}, [tmp_path])
    assert sizes == [2001]
    assert result["content"][0]["text"].count("猫") == 2000
    assert "前 2000 字符" in result["content"][0]["text"]


@pytest.mark.parametrize("name, arguments", [
    ("fs_read_file", {"path": ""}),
    ("fs_read_file", {"path": 7}),
    ("fs_read_file", []),
    ("fs_list_dir", {"path": ""}),
    ("missing_tool", {}),
])
def test_mcp_reports_explicit_failures(tmp_path, name, arguments):
    result = handle_call(name, arguments, [tmp_path])
    assert result["isError"] is True
