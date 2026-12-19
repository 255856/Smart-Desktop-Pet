# -*- coding: utf-8 -*-
"""语音任务的可观测性 + 卡死判定（「语音假死」这一束的回归测试）。

钉死这几条：
  · **启动看门狗**：子进程起来了却一步都不走（CPU=0、零输出）→ 10 秒内判
    卡死、杀整棵进程树、任务落 failed，error 要**看得懂**；
  · 慢 ≠ 卡：CPU 在涨的进程不许被砍；
  · 任务文件带 pid / stage / heartbeat / deadline，心跳真的会刷；
  · 孤儿回收：上一轮进程没了，留着 pending 的任务作废（老格式文件不许崩）；
  · 锁分域：一场翻唱占着重活锁时，speak 照样能受理；
  · status 说真话：解释器同时报「在不在（exists）」和「能不能跑（probe）」；
  · 只读盘点（status）**不许建目录**。

测试自己的产物一律落 tmp_path（data/voice_out 只增不删）。
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

from app.infra.mcp import voice_server as vs  # noqa: E402


# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------

def _cfg(tmp_path, **over) -> dict:
    """一份假配置：所有产物 / 任务文件都落 tmp_path，不碰真的 data/。"""
    cfg = {
        "output_dir": str(tmp_path / "out"),
        "voice_dir": str(tmp_path / "voice"),
        "tts_url": "http://127.0.0.1:9",
        "rvc": {
            "python": str(tmp_path / "py.txt"),
            "root": str(tmp_path / "rvc"),
            "sing_script": str(tmp_path / "sing.py"),
            "fetch_script": str(tmp_path / "fetch.py"),
            "model": "fake.pth",
            "voice_lib": str(tmp_path / "lib"),
            "job_heartbeat_s": 2,          # 心跳快一点，测试别等太久
            # 看门狗**按阶段**配（一个值套所有阶段就是「10 秒误杀下载」的病根）
            "probe_watchdog_s": 1,
            "fetch_watchdog_s": 0,          # 下载/分离是 I/O → 默认关
            "convert_watchdog_s": 1,
            "sing_watchdog_s": 1,
        },
    }
    cfg.update(over)
    return cfg


def _job_file(cfg: dict, job_id: str) -> Path:
    return Path(cfg["output_dir"]) / (job_id + vs.VOICE_JOB_SUFFIX)


def _read(cfg: dict, job_id: str) -> dict:
    path = _job_file(cfg, job_id)
    return json.loads(path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# 启动看门狗：卡住的子进程 10 秒内被判死
# ---------------------------------------------------------------------------

class TestStartupWatchdog:
    """「进程起来了但一步都不走」必须**很快**失败，不能干等墙钟超时。"""

    def test_silent_child_is_killed_quickly(self, monkeypatch):
        """零输出 + CPU 不动 = 卡死（模拟被杀软/加载器拦在启动上）。

        CPU 是打桩的：真起一个 sleep 进程会烧掉几十毫秒启动 CPU，
        那正好是「活着的证据」；这里要模拟的是**一点 CPU 都不烧**的那种。
        """
        monkeypatch.setattr(vs, "_proc_cpu_seconds", lambda pid: 0.0)
        t0 = time.time()
        code, _out, err = vs._run_proc(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            timeout=60.0, startup_watchdog_s=1.0, label="RVC 解释器")
        elapsed = time.time() - t0
        assert code == vs.PROC_STARTUP_STUCK, (code, err[-300:])
        assert elapsed < 20, "看门狗 %.1f 秒才反应过来" % elapsed
        # error 要主人看得懂：说清「几秒没进展」「判定卡死」「这是放弃」
        assert "[启动看门狗]" in err, err[-300:]
        assert "RVC 解释器启动后 1 秒没有任何进展" in err, err[-300:]
        assert "判定卡死" in err, err[-300:]
        assert "被判定无进展而放弃" in err, err[-300:]
        assert "不是跑完了" in err, err[-300:]
        assert _proc_reason_readable(err), "报错要能一句话说清"

    def test_working_child_is_not_killed_for_being_slow(self, monkeypatch):
        """慢 ≠ 卡：CPU 在涨的进程不许被看门狗砍（加载 torch 就是这么慢）。"""
        monkeypatch.setattr(vs, "_proc_cpu_seconds", _growing_cpu())
        code, out, _err = vs._run_proc(
            [sys.executable, "-c",
             "import time; time.sleep(2); print('done', flush=True)"],
            timeout=60.0, startup_watchdog_s=1.0)
        assert code == 0, (code, out)
        assert "done" in out

    def test_tree_cpu_sums_the_whole_subtree(self, monkeypatch):
        """CPU 要按**整棵子树**算：RVC venv 的 python.exe 是启动器，
        它自己 CPU 永远 0，真活在它的子进程里（本机实测如此）。
        只算直子进程就会把正经跑着的推理判成卡死。
        """
        procs = {100: (1, 3), 200: (100, 7), 201: (200, 7), 999: (1, 3)}
        cpus = {100: 0.0, 200: 0.25, 201: 0.25, 999: 5.0}
        monkeypatch.setattr(vs, "_proc_map", lambda: procs)
        monkeypatch.setattr(vs, "_proc_cpu_seconds", lambda pid: cpus.get(pid))
        assert vs._tree_cpu_seconds(100) == 0.5   # 不该把 999 算进来
        assert vs._proc_cpu_seconds(100) == 0.0

    def test_watchdog_uses_the_tree_cpu(self, monkeypatch):
        """看门狗看的是 _tree_cpu_seconds（不是直子进程的 CPU）。"""
        monkeypatch.setattr(vs, "_tree_cpu_seconds", _growing_cpu())
        code, out, _err = vs._run_proc(
            [sys.executable, "-c",
             "import time; time.sleep(2); print('done', flush=True)"],
            timeout=60.0, startup_watchdog_s=1.0, label="RVC 推理进程")
        assert code == 0, (code, out)

    def test_watchdog_off_by_default(self):
        """不给 startup_watchdog_s 就是老行为（墙钟超时才算超时）。"""
        code, _out, err = vs._run_proc(
            [sys.executable, "-c", "import time; time.sleep(30)"], timeout=1.0)
        assert code == vs.PROC_TIMEOUT
        assert "超时" in err


def _proc_reason_readable(err: str) -> str:
    """_proc_reason 要把 [启动看门狗] 那句人话挑出来（不许带日志噪音）。"""
    why = vs._proc_reason(err)
    return why if ("卡死" in why and "[启动看门狗]" not in why) else ""


# ---------------------------------------------------------------------------
# 1.2 分阶段看门狗：按**真实活性**判，I/O 阶段不许误杀
# ---------------------------------------------------------------------------
#
# 现场事故：点歌《起风了》，下载脚本启动 10 秒就被判死（"CPU 也没动"）。
# 下载/分离是**网络 I/O** —— 不出输出、不烧 CPU 本来就是正常的；而且 RVC
# venv 的 python.exe 是启动器，直子进程 CPU 恒 0，真活干在它的子进程里。
# 用户原话：「唱歌本来就耗时间，没必要一会就直接杀掉进程」。
#
# 所以看门狗改成三路活性（任一成立就永久撤掉）：有输出 / 子树 CPU 涨了 /
# 子树里冒出新进程或新线程；秒数按阶段配（fetch 默认 0 = 关）。

def _growing_cpu(step: float = 0.3):
    """每次采样都涨一点的假 CPU ——「还在干活」的进程就该长这样。

    为什么不能返回常数：看门狗现在是**停滞窗口**（连续 N 秒毫无进展才判死），
    返回常数等于「第一次之后再也不涨」= 会被正确地判成停滞。
    """
    box = {"v": 0.0}

    def _f(pid):
        box["v"] += step
        return box["v"]

    return _f


class _FakeStuckProc:
    """一个「起来了却一步都不走」的假子进程：永不输出、永不退出、CPU 恒 0。"""

    pid = 3141592

    def wait(self, timeout=None):
        raise vs.subprocess.TimeoutExpired("fake", timeout)

    def kill(self):
        return None


class TestStageWatchdogs:
    """分阶段 + 分层的活性判据。"""

    def test_stage_defaults_are_per_stage_and_loose(self):
        """默认值表：下载阶段默认关，其余按阶段的量级给（不许再是一个 10）。"""
        d = vs._STAGE_WATCHDOG_DEFAULTS
        assert d["fetch"] >= 60, "下载/分离是 I/O，但停滞窗口要给足（>=60 秒），不许像以前那样关掉"
        assert d["probe"] == 10
        assert d["convert"] == 180, "光 import torch 就要 20+ 秒"
        assert d["sing"] == 120
        # 没配过就用阶段的默认值；配 0 就是真的关
        assert vs._stage_watchdog_s({}, "fetch") == 120.0
        assert vs._stage_watchdog_s({"fetch_watchdog_s": 0}, "fetch") == 0.0
        assert vs._stage_watchdog_s({"convert_watchdog_s": 600}, "convert") == 600.0
        assert vs._stage_watchdog_key("fetch") == "rvc.fetch_watchdog_s"

    def test_fetch_stage_silent_but_cpu_alive_is_not_killed(self, monkeypatch):
        """下载阶段 30 秒没输出，但整棵子树 CPU 在涨 → **不杀**。

        （秒数在测试里缩成 1 秒；线上 fetch_watchdog_s 默认是 0 = 关。）
        """
        monkeypatch.setattr(vs, "_tree_cpu_seconds", _growing_cpu())
        code, _out, err = vs._run_proc(
            [sys.executable, "-c", "import time; time.sleep(2)"],
            timeout=60.0, startup_watchdog_s=1.0,
            label="下载脚本（rvc_fetch.py）", stage="下载",
            config_key=vs._stage_watchdog_key("fetch"))
        assert code == 0, (code, err[-300:])
        assert "[启动看门狗]" not in err

    def test_fetch_stage_three_way_silent_is_not_killed_by_default(self, monkeypatch):
        """下载阶段真三无 → 按 fetch_watchdog_s 判：**默认 0 = 不杀**，靠墙钟。

        这条就是现场事故的回归：三个信号全无，但下载阶段的看门狗是关的，
        所以只能等墙钟（这里是 1 秒），不许 10 秒就判死。
        """
        monkeypatch.setattr(vs, "_proc_map", lambda: {})     # 读不到任何进程
        monkeypatch.setattr(vs, "_proc_cpu_seconds", lambda pid: 0.0)
        guard = vs._stage_watchdog_s({"fetch_watchdog_s": 0}, "fetch")
        assert guard == 0.0
        t0 = time.time()
        code, _out, err = vs._run_proc(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            timeout=1.5, startup_watchdog_s=guard,
            label="下载脚本（rvc_fetch.py）", stage="下载",
            config_key=vs._stage_watchdog_key("fetch"))
        assert code == vs.PROC_TIMEOUT, (code, err[-300:])   # 墙钟兜底，不是看门狗
        assert "[启动看门狗]" not in err, err[-300:]
        assert time.time() - t0 >= 1.0

    def test_convert_stage_silent_but_cpu_alive_is_not_killed(self, monkeypatch):
        """音转音 60 秒没输出，但 CPU 在涨（加载 torch / 读权重）→ 不杀。"""
        monkeypatch.setattr(vs, "_tree_cpu_seconds", _growing_cpu(2.0))
        code, _out, err = vs._run_proc(
            [sys.executable, "-c", "import time; time.sleep(2)"],
            timeout=60.0, startup_watchdog_s=1.0,
            label="RVC 推理进程", stage="音转音",
            config_key=vs._stage_watchdog_key("convert"))
        assert code == 0, (code, err[-300:])

    def test_continuous_output_keeps_it_alive(self, monkeypatch):
        """**持续**有输出 = 活着（每 0.2 秒打一行，窗口 1 秒 → 不会被杀）。

        注意语义：以前是「出过一次输出就永久撤掉看门狗」，那正好放过了今天的事故
        ——子进程打完第一行「下载开始」就冻住，看门狗再也不管，主人干等 5 分钟。
        """
        monkeypatch.setattr(vs, "_tree_cpu_seconds", lambda pid: 0.0)
        monkeypatch.setattr(vs, "_tree_pids_threads", lambda pid: (set(), 0))
        code, out, err = vs._run_proc(
            [sys.executable, "-c",
             "import time\n"
             "for i in range(10):\n"
             "    print('进度 %d' % i, flush=True); time.sleep(0.2)"],
            timeout=60.0, startup_watchdog_s=1.0, stage="人声分离")
        assert code == 0, (code, err[-300:])
        assert "进度 9" in out

    def test_output_once_then_silent_is_still_killed(self, monkeypatch):
        """现场事故回归：**打一行就冻住** → 必须判死（这正是今天卡 5 分钟那条）。"""
        monkeypatch.setattr(vs, "_tree_cpu_seconds", lambda pid: 0.0)
        monkeypatch.setattr(vs, "_tree_pids_threads", lambda pid: (set(), 0))
        code, out, err = vs._run_proc(
            [sys.executable, "-c",
             "import time; print('下载开始', flush=True); time.sleep(30)"],
            timeout=60.0, startup_watchdog_s=1.0, stage="下载",
            config_key=vs._stage_watchdog_key("fetch"))
        assert code == vs.PROC_STARTUP_STUCK, (code, err[-300:])
        assert "下载开始" in out, "它确实打了一行（所以旧逻辑会永久撤掉看门狗）"
        assert "下载" in err

    def test_new_child_process_counts_as_progress(self, monkeypatch):
        """子树里冒出新进程/新线程也算活：纯 I/O 阶段就靠这一路。"""
        seen = {"n": 0}

        def _grow(pid):
            seen["n"] += 1
            return set(range(100, 100 + seen["n"])), 1

        monkeypatch.setattr(vs, "_tree_cpu_seconds", lambda pid: 0.0)
        monkeypatch.setattr(vs, "_tree_pids_threads", _grow)
        code, _out, err = vs._run_proc(
            [sys.executable, "-c", "import time; time.sleep(2)"],
            timeout=60.0, startup_watchdog_s=1.0, stage="人声分离")
        assert code == 0, (code, err[-300:])

    def test_tree_pids_threads_walks_the_whole_subtree(self, monkeypatch):
        """第③路要按**整棵子树**看（别把孙进程漏掉）。"""
        procs = {100: (1, 1), 200: (100, 4), 201: (200, 2), 999: (1, 9)}
        monkeypatch.setattr(vs, "_proc_map", lambda: procs)
        pids, threads = vs._tree_pids_threads(100)
        assert pids == {100, 200, 201}, pids
        assert threads == 7, threads

    def test_probe_stage_stuck_names_stage_and_config_key(self, tmp_path, monkeypatch):
        """⑤ 探针三无 → 杀，error 带**阶段名**和**配置项名**。

        error 还必须说清「这是被判定无进展而放弃，不是跑完了」——
        主人不会以为唱好了，也知道该改哪个配置项。
        """
        monkeypatch.setattr(vs, "_RVC_PYTHON_CHECK", {})
        monkeypatch.setattr(vs, "_proc_map", lambda: {})
        monkeypatch.setattr(vs, "_proc_cpu_seconds", lambda pid: 0.0)
        # 真起一个「被拦在启动上」的进程做不到（进程根本不会出现），
        # 这里用一个**永不退出、永不输出**的假子进程把 _run_proc 走完。
        monkeypatch.setattr(vs.subprocess, "Popen", lambda *a, **k: _FakeStuckProc())
        cfg = _cfg(tmp_path)
        cfg["rvc"]["probe_watchdog_s"] = 1
        (tmp_path / "py.txt").write_bytes(b"x")
        t0 = time.time()
        ok, why = vs._check_rvc_python(cfg)
        assert ok is False, why
        assert time.time() - t0 < 20, "探针没被看门狗拦住"
        assert "解释器自检" in why, why            # 阶段名
        assert "rvc.probe_watchdog_s" in why, why  # 配置项名
        assert "不是跑完了" in why, why
        assert "判定卡死" in why, why

    def test_stuck_message_survives_proc_reason(self, monkeypatch):
        """调用方只把 _proc_reason 那一行给主人看 → 阶段名/配置项名必须在那一行里。"""
        monkeypatch.setattr(vs, "_proc_map", lambda: {})
        monkeypatch.setattr(vs, "_proc_cpu_seconds", lambda pid: 0.0)
        code, _out, err = vs._run_proc(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            timeout=60.0, startup_watchdog_s=1.0,
            label="RVC 推理进程", stage="音转音",
            config_key=vs._stage_watchdog_key("convert"))
        assert code == vs.PROC_STARTUP_STUCK, (code, err[-300:])
        why = vs._proc_reason(err)
        assert "音转音" in why, why
        assert "rvc.convert_watchdog_s" in why, why
        assert "不是跑完了" in why, why


# ---------------------------------------------------------------------------
# 1.5 探针：快速失败 + 失败缓存（不许在同一个任务里重试第二次）
# ---------------------------------------------------------------------------

class TestProbeFailFast:
    _STUCK_ERR = ("\n[启动看门狗] RVC 解释器启动后 10 秒没有任何输出（CPU 也没动），"
                  "判定卡死（可能是杀软/加载器拦截）。已放弃，整棵进程树都杀掉了。")

    def test_probe_does_not_retry_and_caches_the_failure(self, tmp_path, monkeypatch):
        """探针卡死一次就够：**不许**再起第二个注定卡住的进程。"""
        calls = []

        def _stuck(cmd, **kw):
            calls.append(list(cmd))
            return (vs.PROC_STARTUP_STUCK, "", self._STUCK_ERR)

        monkeypatch.setattr(vs, "_run_proc", _stuck)
        monkeypatch.setattr(vs, "_RVC_PYTHON_CHECK", {})
        cfg = _cfg(tmp_path)
        (tmp_path / "py.txt").write_bytes(b"x")
        ok, why = vs._check_rvc_python(cfg)
        assert ok is False
        assert "卡死" in why, why
        assert len(calls) == 1, "同一个任务里重试了 %d 次" % len(calls)
        # 失败要缓存住：再问一次不该再起进程
        ok2, why2 = vs._check_rvc_python(cfg)
        assert ok2 is False and why2 == why
        assert len(calls) == 1, "失败结果没缓存，每次都在重新冻一遍"
        # 面板据此显示 timeout（而不是「就绪」）
        assert vs._rvc_probe_state(cfg)[0] == "timeout"

    def test_probe_passes_watchdog_to_run_proc(self, tmp_path, monkeypatch):
        seen = {}

        def _fake(cmd, **kw):
            seen.update(kw)
            return 0, "E:/py/python.exe", ""

        monkeypatch.setattr(vs, "_run_proc", _fake)
        monkeypatch.setattr(vs, "_RVC_PYTHON_CHECK", {})
        cfg = _cfg(tmp_path)
        (tmp_path / "py.txt").write_bytes(b"x")
        assert vs._check_rvc_python(cfg)[0] is True
        assert seen.get("startup_watchdog_s", 0) > 0, "探针没带启动看门狗"
        assert "解释器" in str(seen.get("label") or ""), seen.get("label")

    def test_fail_ttl_defaults_are_long_and_configurable(self):
        """失败缓存默认 10-30 分钟（60 秒等于每分钟再假死一次）。"""
        from app.core.configuration import companion_config as cc
        raw = cc._read_yaml(cc._default_yaml_path()) or {}
        rvc = (raw.get("voice") or {}).get("rvc") or {}
        ttl = float(rvc.get("probe_fail_ttl_s") or 0)
        assert 600 <= ttl <= 1800, ttl
        # 看门狗**按阶段**：默认值必须宽松（用一个 10 秒套所有阶段就是误杀）
        assert float(rvc.get("probe_watchdog_s") or 0) == 10
        # 下载阶段：纯 I/O，没有 CPU —— 但**健康的子进程 1-2 秒内就会打出第一行进度**，
        # 所以给一个宽松的 60 秒以上既能抓住「启动即冻结」（实测踩到过：0 CPU、0 字节、
        # 无输出地僵住，只能干等 1800 秒墙钟），又不会误杀慢机器。0 = 关也算合规。
        _fetch_wd = float(rvc.get("fetch_watchdog_s") or 0)
        assert _fetch_wd == 0 or _fetch_wd >= 60, _fetch_wd
        assert float(rvc.get("convert_watchdog_s") or 0) == 180
        assert float(rvc.get("sing_watchdog_s") or 0) == 120
        assert "startup_watchdog_s" not in rvc, "老的单一秒数不许留着（会再次套到下载上）"
        assert 2 <= float(rvc.get("job_heartbeat_s") or 0) <= 5
        assert vs._RVC_CHECK_FAIL_TTL_S >= 600


# ---------------------------------------------------------------------------
# 卡死 → 任务文件落 failed（走完整条翻唱链路）
# ---------------------------------------------------------------------------

def _stub_cover_assets(tmp_path, monkeypatch) -> dict:
    """翻唱链路要的本机资产全换成 tmp_path 里的假货。"""
    cfg = _cfg(tmp_path)
    root = Path(cfg["rvc"]["root"])
    for module in ("configs/config", "infer/vc/modules", "infer/vc/pipeline", "infer/audio",
                   "infer/rmvpe", "infer/cli", "tools/pymss/cli"):
        file = root / (module + ".py")
        file.parent.mkdir(exist_ok=True, parents=True)
        file.touch()
    (root / "assets" / "weights").mkdir(parents=True, exist_ok=True)
    (root / "assets" / "weights" / "fake.pth").write_bytes(b"w")
    (tmp_path / "py.txt").write_bytes(b"x")
    (tmp_path / "sing.py").write_text("x", encoding="utf-8")
    (tmp_path / "fetch.py").write_text("x", encoding="utf-8")
    monkeypatch.setattr(vs, "_cfg", lambda: cfg)
    monkeypatch.setattr(vs, "_check_rvc_python", lambda c, timeout=60.0: (True, "就绪"))
    monkeypatch.setattr(vs, "_separate_model", lambda c: (None, None))
    monkeypatch.setattr(vs, "_find_audio_url",
                        lambda song, artist="": ("http://example.com/a.mp3", "测试", ""))
    return cfg


class TestStuckChildFailsTheJob:
    def test_stuck_fetch_lands_failed_with_readable_error(self, tmp_path, monkeypatch):
        cfg = _stub_cover_assets(tmp_path, monkeypatch)
        monkeypatch.setattr(
            vs, "_run_proc",
            lambda *a, **k: (vs.PROC_STARTUP_STUCK, "",
                             "\n[启动看门狗] RVC 解释器启动后 10 秒没有任何输出"
                             "（CPU 也没动），判定卡死（可能是杀软/加载器拦截）。"
                             "已放弃，整棵进程树都杀掉了。"))
        res = vs.handle_cover({"url": "http://example.com/a.mp3", "end": 10})
        job_id = _job_id(_text(res))
        assert job_id, _text(res)
        job = vs.wait_voice_job(job_id, cfg, timeout=60)
        assert job.get("state") == vs.JOB_FAILED, job
        err = str(job.get("error") or "")
        assert "判定卡死" in err, err
        assert "没有任何输出" in err, err
        assert job.get("stage") == "", "终态别还挂着「下载中」这种阶段"
        assert not list(Path(cfg["output_dir"]).glob("*.wav"))


def _text(result: dict) -> str:
    return "\n".join(str(c.get("text", "")) for c in result.get("content", []))


def _job_id(result_text: str) -> str:
    import re
    m = re.search(r"任务号[:：]\s*([A-Za-z0-9_\-]+)", result_text or "")
    return m.group(1) if m else ""


# ---------------------------------------------------------------------------
# 任务可观测：pid / stage / heartbeat / deadline
# ---------------------------------------------------------------------------

class TestJobObservability:
    def test_payload_has_observability_fields(self, tmp_path):
        cfg = _cfg(tmp_path)
        job_id = vs._start_job(
            cfg, "speak", "mcp_voice_speak",
            lambda: (True, {"path": "", "duration": 0.0, "size": 0}))
        vs.wait_voice_job(job_id, cfg, timeout=30)
        job = _read(cfg, job_id)
        assert job.get("pid"), "任务要记下跑它的进程（重启后判孤儿用）"
        assert job.get("heartbeat"), "任务要有心跳"
        assert job.get("deadline"), "任务要有截止时间"
        budget = float(job["deadline"]) - float(job["created"])
        assert 60 <= budget <= 4000, budget
        assert "stage" in job

    def test_heartbeat_is_refreshed_while_running(self, tmp_path, monkeypatch):
        """worker 在跑的时候，heartbeat 要自己往前走（不然外面看不出它还活着）。"""
        cfg = _cfg(tmp_path)
        monkeypatch.setattr(vs, "_rvc_cfg",
                            lambda c: dict((c.get("rvc") or {}),
                                           job_heartbeat_s=2))
        release = {"go": False}

        def _slow():
            deadline = time.time() + 20
            while not release["go"] and time.time() < deadline:
                time.sleep(0.05)
            return True, {"path": "", "duration": 0.0, "size": 0}

        job_id = vs._start_job(cfg, "speak", "mcp_voice_speak", _slow)
        first = _read(cfg, job_id).get("heartbeat")
        time.sleep(3.0)
        second = _read(cfg, job_id).get("heartbeat")
        release["go"] = True
        vs.wait_voice_job(job_id, cfg, timeout=30)
        assert first and second and second > first, (first, second)
        assert _read(cfg, job_id).get("state") == vs.JOB_DONE

    def test_stage_is_reported_by_the_worker(self, tmp_path):
        cfg = _cfg(tmp_path)
        seen = {}

        def _worker():
            vs.report_stage("音转音中")
            seen["stage"] = _read(cfg, job_id_box["id"]).get("stage")
            return True, {"path": "", "duration": 0.0, "size": 0}

        job_id_box = {"id": ""}
        job_id = vs._start_job(cfg, "speak", "mcp_voice_speak", _worker)
        job_id_box["id"] = job_id
        vs.wait_voice_job(job_id, cfg, timeout=30)
        assert seen.get("stage") == "音转音中", seen
        assert _read(cfg, job_id).get("state") == vs.JOB_DONE


# ---------------------------------------------------------------------------
# 孤儿回收
# ---------------------------------------------------------------------------

def _write_pending(cfg: dict, job_id: str, **fields) -> None:
    payload = {"id": job_id, "state": vs.JOB_PENDING, "kind": "sing",
               "tool": "mcp_voice_sing", "text": "", "note": "",
               "created": time.time(), "updated": time.time(),
               "error": "", "path": "", "duration": 0.0, "size": 0}
    payload.update(fields)
    out = Path(cfg["output_dir"])
    out.mkdir(parents=True, exist_ok=True)
    (out / (job_id + vs.VOICE_JOB_SUFFIX)).write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8")


class TestOrphanRecovery:
    def test_dead_pid_pending_job_is_failed(self, tmp_path):
        cfg = _cfg(tmp_path)
        _write_pending(cfg, "sing_dead_0001", pid=2147483,
                       heartbeat=time.time(), deadline=time.time() + 3600)
        fixed = vs.recover_orphan_jobs(cfg)
        assert "sing_dead_0001" in fixed, fixed
        job = _read(cfg, "sing_dead_0001")
        assert job.get("state") == vs.JOB_FAILED
        assert "上一轮进程已退出" in str(job.get("error") or ""), job
        assert job.get("recovered") is True

    def test_old_format_job_without_pid_does_not_crash(self, tmp_path):
        """老任务文件没有 pid / heartbeat / deadline —— 不许崩，照样作废。"""
        cfg = _cfg(tmp_path)
        _write_pending(cfg, "sing_old_0002")
        fixed = vs.recover_orphan_jobs(cfg)
        assert "sing_old_0002" in fixed, fixed
        assert _read(cfg, "sing_old_0002").get("state") == vs.JOB_FAILED

    def test_stale_heartbeat_is_failed(self, tmp_path):
        cfg = _cfg(tmp_path)
        _write_pending(cfg, "sing_slow_0003", pid=2147483,
                       heartbeat=time.time() - 3600,
                       deadline=time.time() + 3600)
        assert "sing_slow_0003" in vs.recover_orphan_jobs(cfg)

    def test_live_job_is_left_alone(self, tmp_path):
        """本进程自己还在跑的任务（pid 活着 + 心跳新鲜）不许被误杀。"""
        cfg = _cfg(tmp_path)
        import os
        _write_pending(cfg, "sing_live_0004", pid=os.getpid(),
                       heartbeat=time.time(), deadline=time.time() + 3600)
        assert vs.recover_orphan_jobs(cfg) == []
        assert _read(cfg, "sing_live_0004").get("state") == vs.JOB_PENDING

    def test_finished_jobs_are_untouched(self, tmp_path):
        cfg = _cfg(tmp_path)
        _write_pending(cfg, "sing_done_0005", state=vs.JOB_DONE, pid=2147483)
        assert vs.recover_orphan_jobs(cfg) == []
        assert _read(cfg, "sing_done_0005").get("state") == vs.JOB_DONE


# ---------------------------------------------------------------------------
# 锁分域：重活在跑，speak 照样能受理
# ---------------------------------------------------------------------------

class TestLockDomains:
    def test_speak_and_heavy_use_different_locks(self):
        assert vs._job_lock("speak") is not vs._job_lock("sing")
        assert vs._job_lock("sing") is vs._job_lock("cover")

    def test_speak_is_accepted_while_cover_runs(self, tmp_path):
        """cover 占着重活锁时，speak（只要 TTS）**还能受理并跑完**。"""
        cfg = _cfg(tmp_path)
        heavy = vs._job_lock("sing")
        assert heavy.acquire(blocking=False)
        try:
            job_id = vs._start_job(
                cfg, "speak", "mcp_voice_speak",
                lambda: (True, {"path": "", "duration": 0.0, "size": 0}))
            job = vs.wait_voice_job(job_id, cfg, timeout=30)
            assert job.get("state") == vs.JOB_DONE, job
        finally:
            heavy.release()

    def test_cover_queues_instead_of_failing(self, tmp_path):
        """重活锁被占 → 后来的重活**排队**（pending + 排队说明），不是立刻 failed。"""
        cfg = _cfg(tmp_path)
        heavy = vs._job_lock("sing")
        assert heavy.acquire(blocking=False)
        try:
            job_id = vs._start_job(
                cfg, "sing", "mcp_voice_sing",
                lambda: (True, {"path": "", "duration": 0.0, "size": 0}))
            time.sleep(0.3)
            job = _read(cfg, job_id)
            assert job.get("state") == vs.JOB_PENDING, job
            assert job.get("queued") is True, job
            assert job.get("stage") == "排队中", job
            assert "排队" in str(job.get("queue_note") or ""), job
        finally:
            heavy.release()
        # 锁一放 → 排队的那个自己接着跑完（终态必写）
        job = vs.wait_voice_job(job_id, cfg, timeout=30)
        assert job.get("state") == vs.JOB_DONE, job
        assert job.get("queued") is False

    def test_queued_job_gives_up_after_its_deadline(self, tmp_path, monkeypatch):
        """排到截止时间还没轮上 → 如实说排队超时（不许永远 pending）。"""
        cfg = _cfg(tmp_path)
        # 任务的预算就 1 秒 —— 锁一直不放，它到点就该放弃
        monkeypatch.setattr(vs, "_job_budget_s", lambda c, k: 1.0)
        heavy = vs._job_lock("sing")
        assert heavy.acquire(blocking=False)
        try:
            job_id = vs._start_job(
                cfg, "sing", "mcp_voice_sing",
                lambda: (True, {"path": "", "duration": 0.0, "size": 0}))
            job = vs.wait_voice_job(job_id, cfg, timeout=30)
            assert job.get("state") == vs.JOB_FAILED, job
            assert "排队" in str(job.get("error") or ""), job
        finally:
            heavy.release()


# ---------------------------------------------------------------------------
# status 说真话：exists / probe / 上次探测时间
# ---------------------------------------------------------------------------

class TestStatusTellsTheTruth:
    def test_status_reports_exists_and_probe(self, tmp_path, monkeypatch):
        cfg = _cfg(tmp_path)
        (tmp_path / "py.txt").write_bytes(b"x")
        monkeypatch.setattr(vs, "_RVC_PYTHON_CHECK", {})
        data = vs.voice_status_payload(cfg, timeout=0.2)
        rvc = data["rvc"]
        assert rvc["python_exists"] is True
        assert rvc["python_ok"] is True, "老字段还要保留（面板在读它）"
        assert rvc["python_probe"] == "unknown", rvc
        assert rvc["python_probe_at"] == 0.0
        assert {"python_exists", "python_probe", "python_probe_at"} <= set(rvc)

    def test_failed_probe_shows_up_as_timeout(self, tmp_path, monkeypatch):
        """探针判过卡死 → 面板必须显示 timeout（而不是「就绪」）。"""
        cfg = _cfg(tmp_path)
        (tmp_path / "py.txt").write_bytes(b"x")
        key = str(vs._rvc_python(cfg))
        monkeypatch.setattr(vs, "_RVC_PYTHON_CHECK", {
            key: ((False, "RVC 解释器启动后 10 秒没有任何输出（CPU 也没动），"
                          "判定卡死（可能是杀软/加载器拦截）。"), time.time())})
        data = vs.voice_status_payload(cfg, timeout=0.2)
        assert data["rvc"]["python_probe"] == "timeout"
        assert data["rvc"]["python_probe_at"] > 0
        assert data["rvc"]["python_probe_time"] not in ("", "没探过")
        monkeypatch.setattr(vs, "_RVC_PYTHON_CHECK", {
            key: ((True, "就绪"), time.time())})
        assert vs.voice_status_payload(cfg, timeout=0.2)["rvc"]["python_probe"] == "ok"

    def test_status_does_not_create_the_out_dir(self, tmp_path):
        """只读盘点不许顺手建目录（控制台会频繁调它）。"""
        cfg = _cfg(tmp_path)
        out = Path(cfg["output_dir"])
        assert not out.exists()
        vs.voice_status_payload(cfg, timeout=0.2)
        assert not out.exists(), "status 把产物目录建出来了"

    def test_search_backend_is_probed_not_hardcoded(self, tmp_path, monkeypatch):
        cfg = _cfg(tmp_path)
        monkeypatch.setattr(vs, "_tavily_key", lambda: "")
        monkeypatch.setattr(vs, "_search_backend_text",
                            vs._search_backend_text)
        text = vs._search_backend_text()
        assert "Tavily" in text and "DuckDuckGo" in text
        assert ("没装 ddgs" in text) or ("已装" in text), text
        assert vs.voice_status_payload(cfg, timeout=0.2)["search_backend"] == text


# ---------------------------------------------------------------------------
# 找歌：Tavily 有结果但没直链 → 降级 DuckDuckGo（说明要写清条数）
# ---------------------------------------------------------------------------

class TestSearchDegradation:
    def test_problems_are_reported(self, monkeypatch):
        """_project_web_search 现在返回 (结果, 后端, problems)。"""
        import app.agents.tools._search as s
        monkeypatch.setattr(vs, "_tavily_key", lambda: "")
        monkeypatch.setattr(s, "_ddg_search", lambda *a, **k: [])
        res, backend, problems = vs._project_web_search("x", 8)
        assert res == [] and backend == ""
        assert any("Tavily" in p for p in problems), problems
        assert any("DuckDuckGo" in p for p in problems), problems

    def test_notes_say_how_many_but_no_direct_link(self, monkeypatch):
        monkeypatch.setattr(
            vs, "_project_web_search",
            lambda q, limit=8, backend="": (
                [{"title": "播放页", "url": "http://example.com/p.html"}],
                "Tavily", []))
        url, backend, notes = vs._search_direct_links("不存在的歌")
        assert url is None
        assert any("返回 1 条" in str(n) and "没有音频直链" in str(n)
                   for n in notes), notes


# ---------------------------------------------------------------------------
# 下载必须**流式落盘** + 停滞/超时自己认账（用户实测：卡在「下载中」16 分钟）
# ---------------------------------------------------------------------------
#
# 事故现场：点《起风了》→ 任务卡在 stage=下载中 16 分钟，心跳正常、临时输出
# 0 字节、语音库里连半成品都没有。根因是老 download() 把整首 read() 进内存、
# 最后才 open(dest,'wb')；urlopen(timeout=120) 只是单次 socket 读超时，服务器
# 慢慢吐字节就能无限期挂着，父进程既看不到输出也看不到文件增长。
#
# 这一组**不联网**：本地起一个 http.server 假音源，专门模拟「吐一点就挂住」
# 和「一直吐但特别慢」。

import http.server          # noqa: E402
import importlib.util       # noqa: E402
import socket               # noqa: E402
import threading            # noqa: E402


def _fetch_mod():
    """加载 scripts/rvc/rvc_fetch.py（不在包里的独立脚本）。"""
    path = ROOT / "scripts" / "rvc" / "rvc_fetch.py"
    spec = importlib.util.spec_from_file_location("_rvc_fetch_dl_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _FakeSource(http.server.BaseHTTPRequestHandler):
    """假音源：mode 由 server.mode / server.payload 决定。"""

    def do_GET(self):  # noqa: N802
        mode = getattr(self.server, "mode", "full")
        body = getattr(self.server, "payload", b"")
        try:
            if mode == "full":
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif mode == "stall":
                # 吐 1KB 然后**挂住**：字节收了一半就再也不来（正是事故形态）
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body[:1024])
                self.wfile.flush()
                time.sleep(getattr(self.server, "hang_s", 60))
            elif mode == "dribble":
                # 一直吐、但吐得极慢：停滞检测抓不到，得靠总时长上限
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'ID3' + b'\x00' * 29)
                self.wfile.flush()
                for _ in range(400):
                    self.wfile.write(b"x" * 16)
                    self.wfile.flush()
                    time.sleep(0.1)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass            # 客户端先跑了 —— 正常，不算失败

    def log_message(self, *a):      # 测试里不要刷屏
        pass


def _fake_source(tmp_path, mode="full", payload=b"", hang_s=60):
    """起一个本地假音源 → (url, server)。用完记得 server.shutdown()。"""
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _FakeSource)
    srv.daemon_threads = True
    srv.mode = mode
    srv.payload = payload
    srv.hang_s = hang_s
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return "http://127.0.0.1:%d/song.mp3" % srv.server_address[1], srv


class TestDownloadStreamsToDisk:
    """正常下载：文件完整、有进度输出、不留 .part。"""

    def test_full_download_writes_file_and_prints_progress(self, tmp_path, capsys, allow_loopback_fetch):
        mod = _fetch_mod()
        # 头几个字节必须像音频：下载完会校验「是不是音频」，
        # 否则一串无意义字节会被正确地判成「拿到的不是音频」。
        blob = b"ID3\x03\x00\x00\x00\x00\x00\x00" + bytes(range(256)) * 1200   # ≈300KB
        url, srv = _fake_source(tmp_path, "full", blob)
        try:
            dest = tmp_path / "song.raw"
            n = mod.download(url, dest, stall_seconds=5, timeout=30)
        finally:
            srv.shutdown()
            srv.server_close()
        assert n == len(blob)
        assert dest.read_bytes() == blob, "落盘内容不完整"
        assert not (tmp_path / "song.raw.part").exists(), "成功也不许留 .part"
        out = capsys.readouterr().out
        lines = [x for x in out.splitlines() if "下载中 已" in x]
        assert lines, "下载期一行进度都没打（父进程就看不到「已 X MB」）：%r" % out
        assert "MB" in lines[0]

    def test_stall_raises_readable_error_and_leaves_no_part(self, tmp_path, capsys, allow_loopback_fetch):
        """吐 1KB 后挂住 → 停滞检测自己认账，不等墙钟。"""
        mod = _fetch_mod()
        url, srv = _fake_source(tmp_path, "stall", b"ID3" + b"y" * 8189, hang_s=60)
        try:
            dest = tmp_path / "song.raw"
            t0 = time.time()
            with pytest.raises(RuntimeError) as ei:
                mod.download(url, dest, stall_seconds=2, timeout=60)
            dt = time.time() - t0
        finally:
            srv.shutdown()
            srv.server_close()
        msg = str(ei.value)
        assert "下载停滞" in msg, msg
        assert "MB" in msg and "已下" in msg, "要说清已经下了多少：%s" % msg
        assert dt < 15, "停滞检测拖了 %.1f 秒才认账" % dt
        assert not dest.exists() and not (tmp_path / "song.raw.part").exists(), \
            "失败后不许留半成品"

    def test_total_timeout_raises_and_leaves_no_part(self, tmp_path, allow_loopback_fetch):
        """一直吐但特别慢 → 总时长上限兜底（不是靠停滞检测）。"""
        mod = _fetch_mod()
        url, srv = _fake_source(tmp_path, "dribble")
        try:
            dest = tmp_path / "song.raw"
            t0 = time.time()
            with pytest.raises(RuntimeError) as ei:
                mod.download(url, dest, stall_seconds=30, timeout=2)
            dt = time.time() - t0
        finally:
            srv.shutdown()
            srv.server_close()
        msg = str(ei.value)
        assert "下载超时" in msg, msg
        assert dt < 15, "总时长上限拖了 %.1f 秒才认账" % dt
        assert not dest.exists() and not (tmp_path / "song.raw.part").exists()

    def test_defaults_are_thirty_seconds_and_five_minutes(self):
        """默认值：停滞 30 秒就放弃、总时长 300 秒 —— 不是 1800 秒墙钟。"""
        mod = _fetch_mod()
        assert mod.DEFAULT_STALL_S == 30
        assert mod.DEFAULT_DOWNLOAD_TIMEOUT_S == 300
        assert mod.CHUNK_BYTES <= 256 * 1024, "块太大等于又把整首读进内存"

    def test_cli_exposes_the_two_knobs(self):
        """两个上限都要能从命令行调（父进程从配置注入）。"""
        src = (ROOT / "scripts" / "rvc" / "rvc_fetch.py").read_text(encoding="utf-8")
        assert "--stall-seconds" in src
        assert "--download-timeout" in src
        assert "os.replace" in src, "必须下完才 rename（中途死掉留 .part 而不是半个正式文件）"


class TestFetchProcessDeathIsNamed:
    """下载脚本没给结果就结束时，别说「脚本没有输出」这种糊话。"""

    def test_killed_process_is_named_as_terminated(self):
        """用户现场：手动 taskkill 掉卡住的进程树 → 别报「（脚本没有输出）」。"""
        text = vs._fetch_death_text(1, "", "", [])
        assert "被终止" in text, text
        assert "脚本没有输出" not in text, text
        assert "1" in text, "要带返回码，主人自己也能查：%s" % text

    def test_normal_exit_without_result_is_not_called_terminated(self):
        """返回码 0 却没 payload = 脚本自己没给结果，不能说「被终止」。"""
        text = vs._fetch_death_text(0, "已下载 1.0 MB -> x.raw", "", [])
        assert "被终止" not in text, text
        assert "没给出结果" in text or "没有给出结果" in text, text

    def test_partial_file_points_at_termination(self):
        """留下了 .part → 下载中途死了（这条线索比返回码更硬）。"""
        text = vs._fetch_death_text(1, "", "", [r"E:\tmp\song.raw.part"])
        assert "被终止" in text and ".part" in text, text

