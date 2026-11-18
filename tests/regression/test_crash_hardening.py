"""crash.log 卫生 + live2d 启动崩溃守卫的回归测试。

对应 2026-11 的 P0：crash.log 里 6 次 access violation 全停在 _ConsolePage
（QWebEnginePage 构造）且进程被系统带走。这里覆盖三件事：
crash.log 的轮转 + 脱敏（不许留密钥 / 不许留完整绝对路径）；
崩溃打点与启动守卫（下次启动能知道「死在哪一步」，并降级重试）；
Job Object 只在 Windows 生效、失败不抛。
"""
from __future__ import annotations

import json
import sys

import pytest

import app.main as m


@pytest.fixture()
def fake_root(tmp_path, monkeypatch):
    """把 _resolve_root() 指到临时目录，绝不动真实 crash.log。"""
    monkeypatch.setattr(m, "_resolve_root", lambda: tmp_path)
    return tmp_path


# ---------- 脱敏 ----------

def test_sanitize_crash_text_removes_keys_and_paths():
    """含假 key 与绝对路径的字符串 → 脱敏后不含 key、也不留完整路径。"""
    raw = (
        "Traceback (most recent call last):\n"
        '  File "E:\\study\\desktop-pet\\app\\main.py", line 1106 in _main_inner\n'
        "    api_key=sk-abcdef1234567890XYZ\n"
        "    Authorization: Bearer abc123def456ghi789\n"
        "    api_key='supersecretvalue' token=deadbeefcafe\n"
        '  File "E:\\Users\\tester\\AppData\\Local\\Temp\\x.py", line 1 in f\n'
        '  File "/home/alice/proj/x.py", line 2 in g\n'
    )
    out = m._sanitize_crash_text(raw)

    assert "sk-abcdef1234567890XYZ" not in out          # 假 key 被抹掉
    assert "abc123def456ghi789" not in out              # Bearer 头被抹掉
    assert "supersecretvalue" not in out
    assert "deadbeefcafe" not in out
    assert "desktop-pet" not in out                     # 工程根目录不再出现
    assert "tester" not in out                          # 用户名不再出现
    assert "alice" not in out
    # 仍然保留可定位信息（文件名 + 行号）
    assert "main.py" in out and "1106" in out


def test_sanitize_crash_text_keeps_short_lines():
    """不含敏感信息的行原样保留（脱敏不能把栈洗成空）。"""
    raw = "Windows fatal exception: access violation\n\nCurrent thread 0x00001234"
    assert m._sanitize_crash_text(raw) == raw


# ---------- 轮转 ----------

def test_rotate_crash_log_keeps_single_backup(tmp_path):
    """crash.log 超过上限 → 轮转成 crash.log.1，且只留一份备份。"""
    crash = tmp_path / "crash.log"
    crash.write_text("x" * (m._CRASH_LOG_MAX_BYTES + 10), encoding="utf-8")
    assert m._rotate_crash_log(crash) is True
    assert not crash.exists()
    assert (tmp_path / "crash.log.1").is_file()

    # 再来一轮：.1 被新内容替换，不会堆出 .2
    crash.write_text("y" * (m._CRASH_LOG_MAX_BYTES + 10), encoding="utf-8")
    assert m._rotate_crash_log(crash) is True
    assert (tmp_path / "crash.log.1").read_text(encoding="utf-8").startswith("y")
    assert not (tmp_path / "crash.log.2").exists()


def test_rotate_crash_log_noop_when_small(tmp_path):
    crash = tmp_path / "crash.log"
    crash.write_text("small", encoding="utf-8")
    assert m._rotate_crash_log(crash) is False
    assert crash.read_text(encoding="utf-8") == "small"


def test_rotate_crash_log_noop_when_missing(tmp_path):
    assert m._rotate_crash_log(tmp_path / "nope.log") is False


# ---------- 异常处理器写入的是脱敏内容 ----------

def test_crash_handler_writes_sanitized_text(fake_root):
    crash = m._crash_log_path()
    try:
        raise RuntimeError("调用失败 key=sk-abcdef1234567890XYZ")
    except RuntimeError:
        m._crash_handler(*sys.exc_info())
    body = crash.read_text(encoding="utf-8")
    assert "sk-abcdef1234567890XYZ" not in body
    assert "RuntimeError" in body


def test_enable_crash_diagnostics_sanitizes_previous_log(fake_root):
    """上一轮 faulthandler 写的原始转储，下次启动就地洗掉。"""
    import faulthandler
    import threading
    crash = m._crash_log_path()
    crash.parent.mkdir(parents=True, exist_ok=True)
    crash.write_text(
        '  File "E:\\study\\desktop-pet\\app\\main.py", line 1 in x\n'
        "    token=abcdef0123456789\n",
        encoding="utf-8")
    prev_hook = threading.excepthook
    prev_fh = m._crash_log_fh
    try:
        m._enable_crash_diagnostics()
        body = crash.read_text(encoding="utf-8")
        assert "abcdef0123456789" not in body
        assert "desktop-pet" not in body
        assert "[session start]" in body
    finally:
        faulthandler.disable()
        if m._crash_log_fh is not None:
            try:
                m._crash_log_fh.close()
            except OSError:
                pass
        m._crash_log_fh = prev_fh
        threading.excepthook = prev_hook


# ---------- 崩溃打点 ----------

def test_crash_mark_writes_crashlog_and_guard(fake_root, monkeypatch):
    """打点：crash.log 里留「正在创建 live2d」，同时写下守卫文件。"""
    crash = m._crash_log_path()
    crash.parent.mkdir(parents=True, exist_ok=True)
    fh = crash.open("a", encoding="utf-8")
    monkeypatch.setattr(m, "_crash_log_fh", fh)
    try:
        m._crash_mark("live2d:construct")
    finally:
        fh.close()
    body = crash.read_text(encoding="utf-8")
    assert "[crash-mark] 正在创建 live2d: live2d:construct" in body
    guard = json.loads(m._live2d_guard_path().read_text(encoding="utf-8"))
    assert guard["stage"] == "live2d:construct"


# ---------- 启动守卫 ----------

def test_prepare_fallback_ignores_absent_guard(fake_root):
    assert m._prepare_live2d_crash_fallback()["crashed"] is False


def test_prepare_fallback_first_crash_enables_software_render(fake_root, monkeypatch):
    """第一次崩 → 下一轮加软渲染 flag，live2d 仍然可用。"""
    monkeypatch.delenv("QTWEBENGINE_CHROMIUM_FLAGS", raising=False)
    m._write_live2d_guard("live2d:build-webengine", 0)
    state = m._prepare_live2d_crash_fallback()
    assert state == {"crashed": True, "attempts": 1, "force_recovery": False}
    assert "--disable-gpu" in m.os.environ["QTWEBENGINE_CHROMIUM_FLAGS"]
    guard = json.loads(m._live2d_guard_path().read_text(encoding="utf-8"))
    assert guard["attempts"] == 1


def test_prepare_fallback_second_crash_stays_in_recovery(fake_root, monkeypatch):
    """连续第二次崩 → 本轮强制 sprite，并把守卫清掉（下一轮还能重试 live2d）。"""
    monkeypatch.setattr(m, "_FORCE_LIVE2D_RECOVERY", False)
    m._write_live2d_guard("live2d:construct", 1)
    state = m._prepare_live2d_crash_fallback()
    assert state["force_recovery"] is True
    assert m._FORCE_LIVE2D_RECOVERY is True
    assert m._live2d_guard_path().exists()


def test_clear_guard_is_idempotent(fake_root):
    m._write_live2d_guard("live2d:construct", 1)
    m._clear_live2d_guard()
    m._clear_live2d_guard()          # 第二次不该抛
    assert not m._live2d_guard_path().exists()


# ---------- Job Object ----------

def test_job_object_limit_flag_value():
    """KILL_ON_JOB_CLOSE 的常量写错就整条链路失效，钉死它。"""
    assert m._JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE == 0x00002000


def test_job_object_skipped_on_non_windows(monkeypatch):
    monkeypatch.setattr(m.sys, "platform", "linux")
    assert m._install_kill_on_close_job() is False


def test_job_object_never_raises():
    """在独立子进程里真跑一次绑定。

    为什么放子进程：绑定会把整个进程树挂进 job，pytest 自己不该被绑进去。
    期望：Windows 上要么 True（绑定成功），要么 False（已被启动器的 job 绑住），
    绝不允许抛 —— 绑定失败不该拦住桌面宠物启动。
    """
    import subprocess
    code = (
        "import app.main as m\n"
        "r = m._install_kill_on_close_job()\n"
        "print('BOUND_IS_BOOL', isinstance(r, bool), 'VALUE', r)\n"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True,
                          text=True, timeout=300)
    assert "BOUND_IS_BOOL True" in proc.stdout, proc.stderr[-2000:]
