"""按功能合并的回归用例。"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path
import pytest
from app.core.qt.qt_compat import QApplication
from app.core.configuration.config import CharacterConfig
from app.ui.chat_window import ChatWindow
from app.ui.chat_window import _job_time_value, _voice_job_deadline
from app.core.qt.qt_compat import QUrl
from app.agents.tools import ToolRegistry, Tool
import threading
from app.infra.mcp import voice_server as vs
from app.modules.voice.job_control import request_cancel


ROOT = Path(__file__).resolve().parents[2]




app = QApplication.instance() or QApplication(sys.argv)


@pytest.fixture(autouse=True)
def _no_asr_native_load(monkeypatch):
    """挡住 ASR 预热真加载 CTranslate2（Windows 上会崩进程）。"""
    from app.modules.voice import asr as asr_mod
    monkeypatch.setattr(asr_mod.SpeechRecognizer, "_get_model",
                        lambda self, *a, **k: None, raising=False)


@pytest.fixture(autouse=True)
def _clean_recovered_fingerprints():
    """每个用例都从「这个进程还没播报过任何遗留任务」开始（互不干扰）。"""
    ChatWindow._VOICE_RECOVERED_FINGERPRINTS.clear()
    yield
    ChatWindow._VOICE_RECOVERED_FINGERPRINTS.clear()


def _cw() -> ChatWindow:
    llm_cfg = type("L", (), {"model": "test", "api_key": "test"})()
    return ChatWindow(llm_cfg, CharacterConfig(name="小汐", persona=""),
                       asr_enabled=False)


def _patch_voice_out(monkeypatch, tmp_path) -> Path:
    """让产物目录指向临时目录（不碰真的 data/voice_out）。

    两处都要打：`_recover_voice_jobs` 用的是 chat_window 模块里那份引用，
    而 read_voice_job → voice_job_path 走的是 utils 里的那份。
    """
    import app.ui.chat_window.voice as _cwmod
    from app.ui.chat_window import utils as _u
    out = tmp_path / "voice_out"
    out.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(_u, "_voice_meta_settings", lambda: (out, ".voice.json"))
    monkeypatch.setattr(_cwmod, "_voice_meta_settings", lambda: (out, ".voice.json"))
    _u._VOICE_ARTIFACT_CACHE.clear()
    return out


def _write_job(out_dir: Path, job_id: str, payload: dict) -> Path:
    path = out_dir / (job_id + ".voicejob.json")
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def _job(job_id: str, state: str, **extra) -> dict:
    """一份任务 json（**最少字段**版 —— 新字段全靠 extra 加上去）。"""
    data = {
        "id": job_id, "state": state, "kind": "sing", "tool": "mcp_voice_sing",
        "text": "", "note": "", "error": "",
        "path": "", "duration": 0.0, "size": 0,
        "created": time.time(), "updated": time.time(),
    }
    data.update(extra)
    return data


def _write_wav(out_dir: Path, name: str = "sing_20260101-120000.wav") -> Path:
    wav = out_dir / name
    wav.write_bytes(b"RIFF0000WAVEfmt ")
    return wav


def test_recovery_puts_pending_job_back_under_watch(tmp_path, monkeypatch):
    """重启后还在 pending 的任务 → 重新盯起来（之后跑完照常补语音条）。"""
    out_dir = _patch_voice_out(monkeypatch, tmp_path)
    job_id = "sing_20260101-120000"
    _write_job(out_dir, job_id, _job(job_id, "pending"))
    cw = _cw()
    cw.chat_view.clear()
    stats = cw._recover_voice_jobs()
    assert stats["pending"] == 1, stats
    assert job_id in cw._voice_pending_jobs, "重启后没把遗留任务捡回来"
    assert cw._voice_job_timer.isActive(), "捡回来了却没开始盯"
    # 它真的在盯：任务跑完 → 语音条自己冒出来
    wav = _write_wav(out_dir)
    _write_job(out_dir, job_id, _job(job_id, "done", path=str(wav),
                                    duration=5.0, size=12800))
    cw._check_voice_jobs()
    assert not cw._voice_pending_jobs
    assert cw._voice_arrived, "跑完了却没补语音条"
    assert "voice-bubble" in cw._voice_bubbles_html(
        cw._voice_arrived[0].tools, msg_ts=cw._voice_arrived[0].ts)


def test_recovery_does_not_replay_done_job(tmp_path, monkeypatch):
    """重启前就合成好的任务 → **不**重播（上一次会话里已经发过那条语音条了）。"""
    out_dir = _patch_voice_out(monkeypatch, tmp_path)
    job_id = "sing_20260101-120000"
    wav = _write_wav(out_dir)
    _write_job(out_dir, job_id, _job(job_id, "done", path=str(wav),
                                     duration=5.0, size=12800))
    cw = _cw()
    cw.chat_view.clear()
    stats = cw._recover_voice_jobs()
    assert stats["done"] == 1, stats
    assert stats["announced"] == 0, stats
    assert not cw._voice_arrived, "合成好的旧结果又被播了一遍（刷屏）"
    assert "这是重启前那次" not in cw.chat_view.toPlainText()


def test_accepted_voice_resolves_after_completion_and_history_reload(tmp_path, monkeypatch):
    import app.ui.chat_window as module
    from app.modules.chat.chat_store import ChatStore
    from app.ui.chat_window.utils import resolve_voice_artifact
    from app.ui.chat_window.message import Message
    out = _patch_voice_out(monkeypatch, tmp_path)
    monkeypatch.setattr(module, "ChatStore", lambda *a, **kw: ChatStore(data_file=tmp_path / "history.db"))
    job_id = "speak_20261119-183711_6356"
    result = "已经受理，任务号：" + job_id
    args = '{"text":"这回声音正常吧？"}'
    _write_job(out, job_id, _job(job_id, "pending", tool="mcp_voice_speak"))
    assert resolve_voice_artifact("mcp_voice_speak", args, result) == {}
    cw = _cw()
    msg = Message(role="assistant", content="等我一下", tools=[("mcp_voice_speak", args, result, "ok")])
    cw.history.append(msg)
    cw._on_tool(*msg.tools[0])
    wav = _write_wav(out, job_id + ".wav")
    _write_job(out, job_id, _job(job_id, "done", tool="mcp_voice_speak", path=str(wav), duration=3.4))
    cw._check_voice_jobs()
    assert len(cw._voice_play_map) == 1
    assert not cw._voice_arrived, "产物应附在原消息中，不能重绘出两条"
    assert cw._voice_bubbles_html(msg.tools).count('class="voice-bubble') == 1
    cw.chat_store.add("assistant", msg.content, tools=[list(t) for t in msg.tools])
    cw.close()
    reopened = _cw()
    assert str(wav) in reopened._voice_play_map.values()
    assert not reopened._voice_arrived, "恢复历史附件不应追加旧播报"
    reopened.close()


def test_recovery_does_not_replay_failed_job(tmp_path, monkeypatch):
    """重启前失败的旧任务 → 不吭声（失败在上一次会话里已经报过了）。"""
    out_dir = _patch_voice_out(monkeypatch, tmp_path)
    job_id = "sing_20260101-120001"
    _write_job(out_dir, job_id, _job(job_id, "failed",
                                     error="音转音失败：显存不够"))
    cw = _cw()
    cw.chat_view.clear()
    stats = cw._recover_voice_jobs()
    assert stats["failed"] == 1, stats
    assert stats["announced"] == 0, stats
    assert not cw._voice_arrived, "旧失败又被播了一遍（刷屏）"
    assert "合成失败" not in cw.chat_view.toPlainText()


def test_recovery_skips_old_jobs(tmp_path, monkeypatch):
    """几天前的 done 任务不再翻出来（历史结果一律不重播）。"""
    out_dir = _patch_voice_out(monkeypatch, tmp_path)
    old = time.time() - 100 * 3600
    _write_job(out_dir, "sing_old", _job("sing_old", "done",
                                        created=old, updated=old))
    cw = _cw()
    cw.chat_view.clear()
    stats = cw._recover_voice_jobs()
    assert stats["done"] == 1, stats
    assert stats["announced"] == 0, stats
    assert not cw._voice_arrived


def test_recovery_is_idempotent(tmp_path, monkeypatch):
    """扫两遍（比如窗口重开）不会把同一条播两次。"""
    out_dir = _patch_voice_out(monkeypatch, tmp_path)
    job_id = "sing_20260101-120000"
    wav = _write_wav(out_dir)
    _write_job(out_dir, job_id, _job(job_id, "done", path=str(wav),
                                     duration=5.0, size=12800))
    cw = _cw()
    cw.chat_view.clear()
    first = cw._recover_voice_jobs()
    second = cw._recover_voice_jobs()
    assert first["done"] == 1, first
    assert second["done"] == 0, second
    assert not cw._voice_arrived, cw._voice_arrived


def test_recovery_summary_is_sent_once(tmp_path, monkeypatch):
    """同一进程里扫两遍（窗口重开）不会把汇总发两次。"""
    out_dir = _patch_voice_out(monkeypatch, tmp_path)
    old = time.time() - 3 * 3600
    _write_job(out_dir, "sing_stale", _job("sing_stale", "pending",
                                           created=old, updated=old))
    cw = _cw()
    cw.chat_view.clear()
    assert cw._recover_voice_jobs()["summary"] == 1
    assert cw._recover_voice_jobs()["summary"] == 0
    assert len(cw._voice_arrived) == 1, cw._voice_arrived


def test_recovery_silent_for_20_failed_jobs_in_24h(tmp_path, monkeypatch):
    """24 小时内 20 个历史 failed → 恢复时**一条都不播**。

    owner 实测的那一幕：早上打开聊天窗，十几条几小时前（甚至 14 小时前）的
    「（这是重启前那次）合成失败」把当时的对话全冲掉了。
    """
    out_dir = _patch_voice_out(monkeypatch, tmp_path)
    now = time.time()
    for i in range(20):
        age = (i + 1) * 3600          # 1 小时前一直排到 20 小时前，全在旧版窗口内
        job_id = "sing_fail_%02d" % i
        _write_job(out_dir, job_id, _job(job_id, "failed",
                                         error="音转音失败：显存不够",
                                         created=now - age,
                                         updated=now - age))
    cw = _cw()
    cw.chat_view.clear()
    stats = cw._recover_voice_jobs()
    assert stats["failed"] == 20, stats
    assert stats["announced"] == 0, "20 条历史失败又被播了一遍：%s" % stats
    assert not cw._voice_arrived
    assert cw.chat_view.toPlainText().strip() == "", cw.chat_view.toPlainText()
    assert not cw._voice_pending_jobs


def test_recovery_at_most_one_summary_for_stale_pending(tmp_path, monkeypatch):
    """5 个 pending 但都超过 30 分钟 → 最多 1 条汇总，且不再盯。"""
    out_dir = _patch_voice_out(monkeypatch, tmp_path)
    now = time.time()
    for i in range(5):
        age = 45 * 60 + i * 60        # 45 分钟前起，全在 30 分钟窗外
        job_id = "sing_stale_%02d" % i
        _write_job(out_dir, job_id, _job(job_id, "pending",
                                         created=now - age, updated=now - age))
    cw = _cw()
    cw.chat_view.clear()
    stats = cw._recover_voice_jobs()
    assert stats["expired"] == 5, stats
    assert stats["pending"] == 0, "超窗的 pending 不该再盯着"
    assert not cw._voice_pending_jobs
    assert stats["summary"] == 1 and stats["announced"] == 1, stats
    assert len(cw._voice_arrived) == 1, "汇总超过一条就是刷屏"
    text = cw.chat_view.toPlainText()
    assert "5" in text and "没再打扰你" in text, text
    assert "这是重启前那次" not in text, text
    assert not cw._voice_job_timer.isActive()


def test_recovery_revives_recent_pending_job_without_chat_noise(tmp_path,
                                                                monkeypatch):
    """1 个 5 分钟内的 pending → 重建监控，聊天里一个字都不加。"""
    out_dir = _patch_voice_out(monkeypatch, tmp_path)
    job_id = "sing_fresh"
    created = time.time() - 5 * 60
    _write_job(out_dir, job_id, _job(job_id, "pending",
                                     created=created, updated=created))
    cw = _cw()
    cw.chat_view.clear()
    stats = cw._recover_voice_jobs()
    assert stats["pending"] == 1, stats
    assert job_id in cw._voice_pending_jobs, "还在跑的任务没接着盯"
    assert cw._voice_job_timer.isActive(), "捡回来了却没开始盯"
    assert stats["summary"] == 0, "还在跑的不该算进「没跑完」汇总"
    assert not cw._voice_arrived
    assert cw.chat_view.toPlainText().strip() == ""


def test_recovery_caps_live_jobs_and_counts_the_rest(tmp_path, monkeypatch):
    """窗口内 pending 太多 → 最多盯 2 个，剩下的只进汇总（不刷屏）。"""
    out_dir = _patch_voice_out(monkeypatch, tmp_path)
    now = time.time()
    for i in range(4):
        job_id = "sing_fresh_%02d" % i
        _write_job(out_dir, job_id, _job(job_id, "pending",
                                         created=now - 60, updated=now - 60))
    cw = _cw()
    cw.chat_view.clear()
    stats = cw._recover_voice_jobs()
    assert stats["pending"] == 2, stats
    assert len(cw._voice_pending_jobs) == 2
    assert stats["summary"] == 1 and stats["announced"] == 1, stats
    assert len(cw._voice_arrived) == 1


def test_recovery_can_be_disabled_for_tests(tmp_path, monkeypatch):
    """恢复逻辑在测试里可关：关掉就不扫目录、不发消息。"""
    out_dir = _patch_voice_out(monkeypatch, tmp_path)
    now = time.time()
    for i in range(3):
        job_id = "sing_disabled_%02d" % i
        _write_job(out_dir, job_id, _job(job_id, "pending",
                                         created=now - 60, updated=now - 60))
    monkeypatch.setattr(ChatWindow, "_VOICE_RECOVER_ENABLED", False)
    cw = _cw()
    cw.chat_view.clear()
    stats = cw._recover_voice_jobs()
    assert stats["scanned"] == 0, stats
    assert not cw._voice_pending_jobs
    assert not cw._voice_arrived
    assert cw.chat_view.toPlainText().strip() == ""


def test_recovery_never_writes_files(tmp_path, monkeypatch):
    """恢复只读不写：产物目录里的文件一个不多一个不少（也不改状态）。"""
    out_dir = _patch_voice_out(monkeypatch, tmp_path)
    now = time.time()
    _write_job(out_dir, "sing_stale_w", _job("sing_stale_w", "pending",
                                             created=now - 2 * 3600,
                                             updated=now - 2 * 3600))
    stale_path = out_dir / "sing_stale_w.voicejob.json"
    before = {p.name: p.read_bytes() for p in out_dir.iterdir()}
    cw = _cw()
    cw.chat_view.clear()
    cw._recover_voice_jobs()
    after = {p.name: p.read_bytes() for p in out_dir.iterdir()}
    assert after == before, "恢复过程动了产物目录里的文件"
    assert json.loads(stale_path.read_text(encoding="utf-8"))["state"] == "pending"
    extra = [p for p in tmp_path.iterdir() if p.name != "voice_out"]
    assert not extra, "往 data/voice_out 之外写东西了：%s" % extra


def test_job_with_past_deadline_finalizes_immediately(tmp_path, monkeypatch):
    """任务 json 写了 deadline 且已过 → 立刻收尾（服务端早停了，别空转半小时）。"""
    out_dir = _patch_voice_out(monkeypatch, tmp_path)
    job_id = "sing_20260101-120002"
    _write_job(out_dir, job_id, _job(job_id, "pending",
                                     deadline=time.time() - 5))
    cw = _cw()
    cw.chat_view.clear()
    cw._track_voice_job("mcp_voice_sing", "{}", "开始唱。任务号：%s" % job_id)
    assert job_id in cw._voice_pending_jobs
    cw._check_voice_jobs()
    assert not cw._voice_pending_jobs, "deadline 早过了还在盯着（空转）"
    assert "合成超时" in cw.chat_view.toPlainText()


def test_job_without_deadline_uses_old_timeout_logic(tmp_path, monkeypatch):
    """老版本 json 没有 deadline → 按老逻辑（登记时间 + job_timeout_s）。"""
    out_dir = _patch_voice_out(monkeypatch, tmp_path)
    job_id = "sing_20260101-120003"
    _write_job(out_dir, job_id, _job(job_id, "pending"))     # 没有 deadline
    cw = _cw()
    cw.chat_view.clear()
    monkeypatch.setattr(cw, "_voice_job_timeout_s", lambda: 60.0)
    cw._track_voice_job("mcp_voice_sing", "{}", "开始唱。任务号：%s" % job_id)
    # 刚登记 1 秒 → 还没到点，继续盯（不能因为「没有 deadline」就判死）
    cw._voice_pending_jobs[job_id]["since"] = time.time()
    cw._check_voice_jobs()
    assert job_id in cw._voice_pending_jobs, "没有 deadline 就把新任务判死了"
    # 登记时间超过 job_timeout_s → 按老逻辑判超时
    cw._voice_pending_jobs[job_id]["since"] = time.time() - 120
    cw._check_voice_jobs()
    assert job_id not in cw._voice_pending_jobs
    assert "合成超时" in cw.chat_view.toPlainText()


def test_future_deadline_does_not_kill_running_job(tmp_path, monkeypatch):
    """deadline 还没到 → 不判死（哪怕已经超过 job_timeout_s）。"""
    out_dir = _patch_voice_out(monkeypatch, tmp_path)
    job_id = "sing_20260101-120004"
    _write_job(out_dir, job_id, _job(job_id, "pending",
                                    deadline=time.time() + 600))
    cw = _cw()
    cw.chat_view.clear()
    monkeypatch.setattr(cw, "_voice_job_timeout_s", lambda: 60.0)
    cw._track_voice_job("mcp_voice_sing", "{}", "开始唱。任务号：%s" % job_id)
    cw._voice_pending_jobs[job_id]["since"] = time.time() - 3600
    cw._check_voice_jobs()
    assert job_id in cw._voice_pending_jobs


@pytest.mark.parametrize("value,expect", [
    (1700000000, 1700000000.0),                 # 数字（秒）
    (1700000000000, 1700000000.0),              # 数字（毫秒）
    ("1700000000", 1700000000.0),               # 数字字符串
    ("", 0.0),
    (None, 0.0),
    ("不是时间", 0.0),
])
def test_job_time_value_parses_defensively(value, expect):
    """时间字段写成什么样都得认，读不懂就 0（回落老逻辑，不判死）。"""
    assert _job_time_value(value) == pytest.approx(expect)


def test_job_time_value_accepts_iso_string():
    """ISO 时间串（别人可能这么写）也认。"""
    got = _job_time_value("2026-01-31T12:00:00")
    assert got > 0
    assert time.strftime("%Y-%m-%d %H", time.localtime(got)) == "2026-01-31 12"


def test_voice_job_deadline_missing_key_is_zero():
    """`_voice_job_deadline` 遇到没这个字段的 json 只能返回 0（=按老逻辑）。"""
    assert _voice_job_deadline({}) == 0.0
    assert _voice_job_deadline({"state": "pending"}) == 0.0
    assert _voice_job_deadline({"deadline": "garbage"}) == 0.0


def test_pending_voice_row_shows_stage_not_done(tmp_path, monkeypatch):
    """合成还在跑的那一步：显示「进行中·分离中」，**不许**显示 [完成]。"""
    out_dir = _patch_voice_out(monkeypatch, tmp_path)
    job_id = "sing_20260101-120005"
    _write_job(out_dir, job_id, _job(job_id, "pending", stage="分离中"))
    cw = _cw()
    result = "已经受理：开始按旋律唱这段词。任务号：%s" % job_id
    cw._track_voice_job("mcp_voice_sing", '{"lyrics":"啦啦啦"}', result)
    cw._tools_collapsed_by_msg[1] = False        # 展开态（完整行）
    html = cw._tool_steps_html([("mcp_voice_sing", '{"lyrics":"啦啦啦"}',
                                 result, "ok")], msg_id=1)
    assert "分离中" in html, html
    assert "[进行中]" in html, html
    assert "[完成]" not in html, "还在合成却显示「完成」——看起来跑完了其实没好"


def test_pending_voice_row_without_stage_says_running(tmp_path, monkeypatch):
    """json 里没有 stage（老版本）→ 只说「进行中」，**不编**阶段。"""
    out_dir = _patch_voice_out(monkeypatch, tmp_path)
    job_id = "sing_20260101-120006"
    _write_job(out_dir, job_id, _job(job_id, "pending"))
    cw = _cw()
    result = "已经受理。任务号：%s" % job_id
    cw._track_voice_job("mcp_voice_sing", "{}", result)
    cw._tools_collapsed_by_msg[2] = False
    html = cw._tool_steps_html([("mcp_voice_sing", "{}", result, "ok")], msg_id=2)
    assert "进行中" in html, html
    assert "分离中" not in html and "下载中" not in html, "阶段是编的"


def test_stage_change_updates_running_row(tmp_path, monkeypatch):
    """阶段变了（分离中 → 音转音中）→ 界面上的「进行中」跟着走。"""
    out_dir = _patch_voice_out(monkeypatch, tmp_path)
    job_id = "sing_20260101-120007"
    _write_job(out_dir, job_id, _job(job_id, "pending", stage="下载中"))
    cw = _cw()
    cw.chat_view.clear()
    result = "已经受理。任务号：%s" % job_id
    cw._track_voice_job("mcp_voice_sing", "{}", result)
    cw._tools_collapsed_by_msg[3] = False
    assert "下载中" in cw._tool_steps_html(
        [("mcp_voice_sing", "{}", result, "ok")], msg_id=3)
    _write_job(out_dir, job_id, _job(job_id, "pending", stage="音转音中"))
    cw._check_voice_jobs()
    assert cw._voice_pending_jobs[job_id]["stage"] == "音转音中"
    assert "音转音中" in cw._tool_steps_html(
        [("mcp_voice_sing", "{}", result, "ok")], msg_id=3)


def test_finished_voice_row_goes_back_to_done(tmp_path, monkeypatch):
    """任务真跑完了 → 那一行回到正常的成败标记（别永远「进行中」）。"""
    out_dir = _patch_voice_out(monkeypatch, tmp_path)
    job_id = "sing_20260101-120008"
    _write_job(out_dir, job_id, _job(job_id, "pending", stage="分离中"))
    cw = _cw()
    cw.chat_view.clear()
    result = "已经受理。任务号：%s" % job_id
    cw._track_voice_job("mcp_voice_sing", "{}", result)
    wav = _write_wav(out_dir, "sing_20260101-120008.wav")
    _write_job(out_dir, job_id, _job(job_id, "done", path=str(wav),
                                     duration=4.0, size=9000))
    cw._check_voice_jobs()
    assert job_id not in cw._voice_pending_jobs
    cw._tools_collapsed_by_msg[4] = False
    html = cw._tool_steps_html([("mcp_voice_sing", "{}", result, "ok")], msg_id=4)
    assert "[完成]" in html, html
    assert "[进行中]" not in html, html


def test_collapsed_preview_also_shows_stage(tmp_path, monkeypatch):
    """折叠态（主人**默认**看到的那一行）也要写「进行中·阶段」。"""
    out_dir = _patch_voice_out(monkeypatch, tmp_path)
    job_id = "sing_20260101-120009"
    _write_job(out_dir, job_id, _job(job_id, "pending", stage="下载中"))
    cw = _cw()
    result = "已经受理。任务号：%s" % job_id
    cw._track_voice_job("mcp_voice_sing", "{}", result)
    cw._tools_collapsed_by_msg[9] = True         # 折叠态（默认）
    html = cw._tool_steps_html([("mcp_voice_sing", "{}", result, "ok")], msg_id=9)
    assert "下载中" in html, html
    assert "进行中" in html, html
    assert "✓" not in html, html


def test_reopened_window_does_not_repost_same_job(tmp_path, monkeypatch):
    """关掉聊天窗再打开（**新窗口实例**）不会把那条汇总重发一遍。"""
    out_dir = _patch_voice_out(monkeypatch, tmp_path)
    job_id = "sing_20260101-120010"
    old_ts = time.time() - 3 * 3600
    _write_job(out_dir, job_id, _job(job_id, "pending",
                                     created=old_ts, updated=old_ts))
    first = _cw()
    first.chat_view.clear()
    assert first._recover_voice_jobs()["summary"] == 1
    assert len(first._voice_arrived) == 1
    second = _cw()          # 关掉又打开 = 新实例
    second.chat_view.clear()
    stats = second._recover_voice_jobs()
    assert stats["summary"] == 0, "同一条汇总又发了一遍"
    assert not second._voice_arrived


def test_cancelled_job_never_pushes_audio_and_can_be_retried(tmp_path, monkeypatch):
    out = _patch_voice_out(monkeypatch, tmp_path)
    cw = _cw()
    job_id = "speak_cancel_action"
    _write_job(out, job_id, _job(job_id, "pending"))
    result = "任务号：" + job_id
    cw._track_voice_job("mcp_voice_speak", "{}", result)
    html = cw._tool_steps_html([("mcp_voice_speak", "{}", result)], msg_id=11)
    assert "取消合成" in html
    cw._on_chat_anchor_clicked(QUrl("#voice-cancel-" + job_id))
    assert (out / (job_id + ".voicejob.json.cancel")).is_file()
    audio = out / "late.wav"
    audio.write_bytes(b"late audio")
    _write_job(out, job_id, _job(job_id, "done", path=str(audio)))
    cw._check_voice_jobs()
    assert not any(msg.tools for msg in cw._voice_arrived)
    _write_job(out, job_id, _job(job_id, "cancelled"))
    assert "重新合成" in cw._tool_steps_html([("mcp_voice_speak", "{}", result)])
    called = []
    registry = ToolRegistry()
    def speak():
        called.append(True)
        _write_job(out, "new_job", _job("new_job", "pending"))
        return "任务号：new_job"
    registry.register(Tool(name="mcp_voice_speak", description="test", parameters={}, fn=speak))
    cw.registry = registry
    cw._on_chat_anchor_clicked(QUrl("#voice-retry-" + job_id))
    deadline = time.monotonic() + 3
    while "new_job" not in cw._voice_pending_jobs and time.monotonic() < deadline:
        QApplication.processEvents()
        time.sleep(0.01)
    assert called == [True]
    assert "new_job" in cw._voice_pending_jobs
    cw._voice_job_timer.stop()
    cw.close()


def test_cancel_running_process_has_no_published_audio(tmp_path):
    cfg = {"output_dir": str(tmp_path)}
    entered = threading.Event()

    def worker():
        entered.set()
        vs._run_proc([sys.executable, "-c", "import time; time.sleep(30)"], timeout=40)
        out = tmp_path / "cancel_test.wav"
        out.write_bytes(b"audio")
        return True, {"path": str(out)}

    job_id = vs._start_job(cfg, "speak", "mcp_voice_speak", worker, job_id="cancel_test")
    assert entered.wait(3)
    request_cancel(vs.voice_job_path(job_id, cfg))
    job = vs.wait_voice_job(job_id, cfg, timeout=5)
    assert job["state"] == "cancelled"
    assert not job["path"]
    assert not (tmp_path / "cancel_test.wav").exists()


def test_cancel_queued_job_does_not_run(tmp_path):
    cfg = {"output_dir": str(tmp_path)}
    lock = vs._job_lock("sing")
    lock.acquire()
    ran = threading.Event()
    try:
        job_id = vs._start_job(cfg, "sing", "mcp_voice_sing", lambda: ran.set())
        request_cancel(vs.voice_job_path(job_id, cfg))
        time.sleep(0.1)
    finally:
        lock.release()
    job = vs.wait_voice_job(job_id, cfg, timeout=4)
    assert job["state"] == "cancelled"
    assert not ran.is_set()
