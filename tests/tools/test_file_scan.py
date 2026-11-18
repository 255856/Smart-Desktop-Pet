from app.core.file_scan import glob_matches, scan_summary, walk


def test_unmatched_files_still_count_toward_budget(tmp_path):
    for i in range(30):
        (tmp_path / f"{i}.txt").touch()
    state = {}
    paths = list(walk(tmp_path, state, max_entries=5))
    assert len(paths) == state["visited"] == 5
    assert state["truncated"]
    assert "尚未搜索完" in scan_summary(state)


def test_prunes_dependencies_and_obeys_cancel(tmp_path):
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "hidden.py").touch()
    (tmp_path / "main.py").touch()
    state = {}
    assert [x.name for x in walk(tmp_path, state)] == ["main.py"]
    assert state["skipped"] == 1
    assert not list(walk(tmp_path, {}, cancelled=lambda: True))


def test_recursive_glob_matches_files_at_root_and_nested():
    assert glob_matches("main.py", "**/*.py")
    assert glob_matches("app/core/main.py", "app/**/*.py")
    assert not glob_matches("app/core/main.txt", "**/*.py")
