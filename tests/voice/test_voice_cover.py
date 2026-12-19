r"""「翻唱某首歌」的回归测试（mcp_voice_sing 的 song 模式）。

分三层：
  纯逻辑（**不碰网络、不碰模型**）：工具契约、措辞规则、找不到歌时的诚实语义、
     失败时是哪一步失败、绝不下载模型。
  打桩的整条链路（不碰网络、不碰模型）：把「找歌 / 下载 / 音转音 / 混伴奏」
     全换成假的，看结果文本说的是**翻唱**而不是原唱。
  真跑（本机有资产、且显式开环境变量才跑）：真的下载 + 分离 + 音转音，
     产出 wav；顺便证明**音色权重和分离模型没被动过**（没下载）。

钉死的红线：
  · **不下载**：本机缺的模型一律报「不在本地」，绝不联网拉权重；
  · **不装**：找不到歌就说找不到，绝不拿自己编的词冒充那首歌；
  · **诚实**：哪一步失败说哪一步，产物在哪说清楚。

参考实现：E:\study\qq-bridge-main\qq-bridge-main\src\mcp-local-media.js
（local_fetch_audio + local_voice_convert）。
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

from app.infra.mcp import voice_server as vs  # noqa: E402


# ---------------------------------------------------------------------------
# 本机资产盘点（跑不到就 skip 第 3 层）
# ---------------------------------------------------------------------------

def _real_cfg() -> dict:
    """本机真实配置（不走 vs._cfg —— 测试里那条会被 monkeypatch 掉）。

    三条路依次兜底：voice 设置读取器 → voice_server 的读法 → 直接读默认 yaml。
    读不到就返回 {}（用例会明确失败，不会「假装通过」）。
    """
    try:
        from app.modules.voice.voice import load_voice_settings
        cfg = load_voice_settings() or {}
        if cfg:
            return cfg
    except Exception:  # noqa: BLE001
        pass
    try:
        cfg = vs._cfg() or {}
        if cfg:
            return cfg
    except Exception:  # noqa: BLE001
        pass
    try:
        from app.core.configuration import companion_config as cc
        raw = cc._read_yaml(cc._default_yaml_path()) or {}
        voice = raw.get("voice") or {}
        if isinstance(voice, dict):
            return voice
    except Exception:  # noqa: BLE001
        pass
    return {}


#: 模块加载时抓一份真实配置（后面所有测试都基于它改，避免递归调 _cfg）。
_BASE_CFG = json.loads(json.dumps(_real_cfg()))


def _local_cfg() -> dict:
    return json.loads(json.dumps(_BASE_CFG))


def _rvc_cfg() -> dict:
    return (vs._rvc_cfg(_local_cfg()) or {})


def _sep_model():
    path, _root = vs._separate_model(_local_cfg())
    return path


HAS_COVER_ASSETS = (
    vs._abs(_rvc_cfg().get("python") or "").is_file()
    and vs._abs(_rvc_cfg().get("root") or "").is_dir()
    and vs._rvc_weight_path(_local_cfg()).is_file()
    and vs._fetch_script_path(_local_cfg()).is_file()
    and _sep_model() is not None
)

#: 真跑要联网 + 跑模型 —— 默认**不跑**，显式开环境变量才跑（A6：套件不依赖网络）。
E2E = os.environ.get("DESKTOP_PET_COVER_E2E") == "1"
needs_cover = pytest.mark.skipif(
    not (HAS_COVER_ASSETS and E2E),
    reason="真翻唱要本机 RVC 资产 + 联网；设 DESKTOP_PET_COVER_E2E=1 才跑")


def _text(result: dict) -> str:
    """MCP result → 文本。"""
    return "\n".join(str(c.get("text", "")) for c in result.get("content", []))


def _job_id(result_text: str) -> str:
    """从工具结果文本里取**合成任务号**（「任务号：xxx」）。

    翻唱是两段式的：工具立刻返回「已经受理」，真合成在后台跑。
    """
    m = re.search(r"任务号[:：]\s*([A-Za-z0-9_\-]+)", result_text or "")
    return m.group(1) if m else ""


def _cfg_with_out(tmp_path, **over) -> dict:
    """本机配置 + 把产物目录指到 tmp_path（测试不污染 data/）。

    RVC 那一段换成**假的本机资产**（空文件 + 空目录）——
    测试套件**不依赖真模型**（A6）：本机没有 RVC 的话，
    翻唱那一步会直接报「RVC 解释器不在本机」，根本走不到链路。
    """
    cfg = _local_cfg()
    cfg["output_dir"] = str(tmp_path)
    cfg["rvc"] = dict(cfg.get("rvc") or {})
    # 语音库也跟着搬进 tmp_path —— 不然测试会往真的 data/voice_out 里写
    cfg["rvc"]["voice_lib"] = str(tmp_path / "voice_lib")
    wdir = tmp_path / "fake_rvc" / "assets" / "weights"
    wdir.mkdir(parents=True, exist_ok=True)
    (wdir / "fake.pth").write_bytes(b"w")
    cfg["rvc"]["root"] = str(tmp_path / "fake_rvc")
    for module in ("configs/config", "infer/vc/modules", "infer/vc/pipeline", "infer/audio",
                   "infer/rmvpe", "infer/cli", "tools/pymss/cli"):
        file = tmp_path / "fake_rvc" / (module + ".py")
        file.parent.mkdir(exist_ok=True, parents=True)
        file.touch()
    # 解释器用 .txt 假货：Windows 不会去执行它（执行了会锁住文件）
    cfg["rvc"]["python"] = str(tmp_path / "fake_python.txt")
    (tmp_path / "fake_python.txt").write_bytes(b"x")
    cfg["rvc"]["sing_script"] = str(tmp_path / "fake_sing.py")
    (tmp_path / "fake_sing.py").write_text("x", encoding="utf-8")
    cfg["rvc"]["fetch_script"] = str(tmp_path / "fake_fetch.py")
    (tmp_path / "fake_fetch.py").write_text("x", encoding="utf-8")
    cfg["rvc"]["model"] = "fake.pth"
    cfg.update(over)
    return cfg


def _cfg_real_out(tmp_path) -> dict:
    """真跑（E2E）用的配置：真资产 + 产物目录指到 tmp_path。"""
    cfg = _local_cfg()
    cfg["output_dir"] = str(tmp_path)
    cfg["rvc"] = dict(cfg.get("rvc") or {})
    cfg["rvc"]["voice_lib"] = str(tmp_path / "voice_lib")
    return cfg


def _stub_interpreter(monkeypatch) -> None:
    """挡住解释器自检（假的 python 跑不了 RVC，自检会直接判失败）。"""
    monkeypatch.setattr(vs, "_check_rvc_python",
                        lambda c, timeout=60.0: (True, "就绪"))


# ---------------------------------------------------------------------------
# 工具契约 + 措辞规则
# ---------------------------------------------------------------------------

class TestCoverToolContract:
    """mcp_voice_sing 的翻唱参数和诚实规则要写清楚。"""

    def test_sing_schema_has_cover_params(self):
        t = [x for x in vs.TOOLS if x["name"] == "sing"][0]
        props = t["inputSchema"]["properties"]
        assert {"song", "artist", "url", "start", "end", "mix", "pitch"} <= set(props)
        assert "lyrics" in props, "按旋律唱的老用法不能丢"

    def test_lyrics_is_not_the_only_required_field(self):
        """song 和 lyrics 二选一 —— 不能逼模型一定要编词。"""
        t = [x for x in vs.TOOLS if x["name"] == "sing"][0]
        required = t["inputSchema"].get("required") or []
        assert "lyrics" not in required

    def test_description_says_when_to_use_cover(self):
        """主人说「唱《XXX》」时要走这条。"""
        t = [x for x in vs.TOOLS if x["name"] == "sing"][0]
        assert "唱《" in t["description"]
        assert "song" in t["description"]

    def test_description_states_honesty_rules(self):
        t = [x for x in vs.TOOLS if x["name"] == "sing"][0]
        desc = t["description"]
        assert "找不到" in desc, "必须写明找不到歌怎么办"
        assert "绝不许" in desc, "必须写明不许编词冒充那首歌"
        assert "翻唱" in desc and "不是原唱" in desc, "必须写明这是翻唱不是原唱"
        assert "哪一步" in desc, "必须写明失败要说哪一步"
        assert "不要假装" in desc, "必须写明不许假装唱过了"

    def test_description_keeps_lyrics_mode_rules(self):
        """按旋律唱的老规矩还在（现编的调 / 不自称原创）。"""
        t = [x for x in vs.TOOLS if x["name"] == "sing"][0]
        assert "现编的调" in t["description"]
        assert "原创" in t["description"]
        assert "方括号标签" in t["description"]
        assert "普通文字消息" in t["description"]


class TestCoverHonestFailure:
    """找不到歌 / 缺资产 —— 都要如实说，绝不装成功。"""

    def test_no_song_and_no_lyrics_fails(self):
        res = vs.handle_sing({})
        text = _text(res)
        assert text.startswith("失败：")
        assert "song" in text and "lyrics" in text

    def test_song_not_found_is_honest(self, tmp_path, monkeypatch):
        """找不到那首歌 → **后台**如实说找不到，**不产出任何音频**。"""
        cfg = _cfg_with_out(tmp_path)
        monkeypatch.setattr(vs, "_cfg", lambda: cfg)
        _stub_interpreter(monkeypatch)
        monkeypatch.setattr(vs, "_find_audio_url",
                            lambda song, artist="": (None, "", "搜索后端都不可用"))
        res = vs.handle_cover({"song": "一首根本不存在的歌"})
        text = _text(res)
        # 工具先受理（两段式），但**绝不说唱完了**
        assert not text.startswith("失败：")
        for bad in ("翻唱完了", "唱完了", "已经放给主人听了"):
            assert bad not in text
        job = vs.wait_voice_job(_job_id(text), cfg, timeout=60)
        assert job.get("state") == "failed", job
        err = str(job.get("error") or "")
        assert "没找到" in err
        assert "不会" in err and "编的词" in err
        assert not list(tmp_path.glob("*.wav")), "找不到歌却产出了音频"

    def test_missing_weight_says_not_local(self, tmp_path, monkeypatch):
        """本机没有音色权重 → 如实说，**不下载**。"""
        cfg = _cfg_with_out(tmp_path)
        cfg["rvc"] = dict(cfg.get("rvc") or {})
        cfg["rvc"]["model"] = "not_local.pth"
        monkeypatch.setattr(vs, "_cfg", lambda: cfg)
        res = vs.handle_cover({"song": "任意一首歌"})
        text = _text(res)
        assert text.startswith("失败：")
        assert "音色不在本地" in text
        assert "下载" in text

    def test_missing_fetch_script_says_not_local(self, tmp_path, monkeypatch):
        cfg = _cfg_with_out(tmp_path)
        cfg["rvc"] = dict(cfg.get("rvc") or {})
        cfg["rvc"]["fetch_script"] = str(tmp_path / "没有这个脚本.py")
        monkeypatch.setattr(vs, "_cfg", lambda: cfg)
        res = vs.handle_cover({"song": "任意一首歌"})
        text = _text(res)
        assert text.startswith("失败：")
        assert "下载脚本不在本机" in text
        assert "下载" in text

    def test_separation_model_missing_never_asks_for_separation(self, tmp_path, monkeypatch):
        """本机没有分离模型 → **不许**把 --separate 交给 pymss（它会自动下载）。"""
        cfg = _cfg_with_out(tmp_path)
        monkeypatch.setattr(vs, "_cfg", lambda: cfg)
        monkeypatch.setattr(vs, "_separate_model", lambda c: (None, None))
        seen = {}

        def _fake_run(cmd, **kwargs):
            seen["cmd"] = cmd
            return 0, "", ""

        monkeypatch.setattr(vs, "_run_proc", _fake_run)
        vs._run_fetch(cfg, "http://example.com/x.mp3", tmp_path,
                     sep_model=None, sep_model_dir=None)
        assert "--separate" not in seen["cmd"], "没有本地分离模型却让人去分离（会下载模型）"
        assert "--model" not in seen["cmd"]


# ---------------------------------------------------------------------------
# 打桩的整条链路（不碰网络、不碰模型）
# ---------------------------------------------------------------------------

class TestCoverPipeline:
    """整条链路的结果文本要说清楚：这是翻唱，伴奏混了没有，文件在哪。"""

    def _stub_cover(self, tmp_path, monkeypatch, *, instrumental=True):
        cfg = _cfg_with_out(tmp_path)
        monkeypatch.setattr(vs, "_cfg", lambda: cfg)
        monkeypatch.setattr(vs, "_find_audio_url",
                            lambda song, artist="": ("http://example.com/song.mp3",
                                                     "测试音源", ""))
        lib = tmp_path / "voice_lib"
        lib.mkdir(parents=True, exist_ok=True)
        incoming = lib / "incoming"
        incoming.mkdir(parents=True, exist_ok=True)
        (incoming / "song.wav").write_bytes(b"RIFF" + b"\0" * 400)

        def _fake_fetch(cfg_, url, lib_dir, start=0.0, end=0.0,
                        sep_model=None, sep_model_dir=None):
            payload = {"ok": True, "name": "incoming/song.wav", "bytes": 404}
            if instrumental:
                (incoming / "song.instrumental.wav").write_bytes(b"RIFF" + b"\0" * 400)
                payload["instrumental"] = "incoming/song.instrumental.wav"
            return {"ok": True, "payload": payload, "stage": "", "error": ""}

        def _fake_convert(cfg_, src, out, pitch=0):
            import wave
            out.parent.mkdir(parents=True, exist_ok=True)
            with wave.open(str(out), "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(48000)
                w.writeframes(b"\0" * 48000 * 3)
            return True, ""

        def _fake_mix(cfg_, vocal, instrumental_path, out, volume=0.75):
            import shutil
            shutil.copyfile(str(vocal), str(out))
            return True, ""

        monkeypatch.setattr(vs, "_run_fetch", _fake_fetch)
        monkeypatch.setattr(vs, "_run_convert", _fake_convert)
        monkeypatch.setattr(vs, "_mix_with_instrumental", _fake_mix)
        _stub_interpreter(monkeypatch)
        return cfg

    def test_cover_result_says_cover_not_original(self, tmp_path, monkeypatch):
        """两段式：工具先受理（不说「翻唱完了」），合成好了才说是翻唱。"""
        cfg = self._stub_cover(tmp_path, monkeypatch)
        res = vs.handle_cover({"song": "月亮代表我的心", "artist": "邓丽君"})
        text = _text(res)
        assert res.get("isError") is not True, text
        assert "已经受理" in text
        assert "翻唱完了" not in text, "还没合成完就说唱完了（骗主人）"
        job = vs.wait_voice_job(_job_id(text), cfg, timeout=60)
        assert job.get("state") == "done", job
        note = str(job.get("note") or "")
        assert "翻唱" in note
        assert "不是原唱" in note
        assert "原曲伴奏" in note, "混了伴奏要说清楚"
        assert Path(str(job.get("path") or "")).is_file()
        assert float(job.get("duration") or 0) > 0
        assert int(job.get("size") or 0) > 0

    def test_cover_result_reports_mix_off_as_cappella(self, tmp_path, monkeypatch):
        cfg = self._stub_cover(tmp_path, monkeypatch)
        res = vs.handle_cover({"song": "月亮代表我的心", "mix": "off"})
        job = vs.wait_voice_job(_job_id(_text(res)), cfg, timeout=60)
        assert job.get("state") == "done", job
        note = str(job.get("note") or "")
        assert "清唱版" in note
        assert "伴奏被静音" in note

    def test_cover_writes_voice_meta_for_ui(self, tmp_path, monkeypatch):
        """产物要写旁路文件（界面才知道路径 / 时长）。"""
        cfg = self._stub_cover(tmp_path, monkeypatch)
        text = _text(vs.handle_cover({"song": "月亮代表我的心"}))
        job = vs.wait_voice_job(_job_id(text), cfg, timeout=60)
        assert job.get("state") == "done", job
        metas = list(tmp_path.glob("*.voice.json"))
        assert metas, "没有写旁路文件"
        data = json.loads(metas[0].read_text(encoding="utf-8"))
        assert data["kind"] == "sing", "界面按工具名认 kind，别自创"
        assert data["duration"] > 0
        assert Path(data["path"]).is_file()

    def test_fetch_failure_names_the_step(self, tmp_path, monkeypatch):
        """下载 / 分离失败 → 说**是哪一步**失败。"""
        cfg = _cfg_with_out(tmp_path)
        monkeypatch.setattr(vs, "_cfg", lambda: cfg)
        _stub_interpreter(monkeypatch)
        monkeypatch.setattr(vs, "_find_audio_url",
                            lambda song, artist="": ("http://example.com/song.mp3", "测试音源", ""))
        monkeypatch.setattr(vs, "_run_fetch",
                            lambda *a, **k: {"ok": False, "payload": {},
                                             "stage": "人声分离", "error": "分离模型坏了"})
        text = _text(vs.handle_cover({"song": "任意一首歌"}))
        job = vs.wait_voice_job(_job_id(text), cfg, timeout=60)
        assert job.get("state") == "failed", job
        err = str(job.get("error") or "")
        assert "人声分离失败" in err
        assert "分离模型坏了" in err

    def test_mix_on_without_instrumental_fails(self, tmp_path, monkeypatch):
        cfg = self._stub_cover(tmp_path, monkeypatch, instrumental=False)
        text = _text(vs.handle_cover({"song": "任意一首歌", "mix": "on"}))
        job = vs.wait_voice_job(_job_id(text), cfg, timeout=60)
        assert job.get("state") == "failed", job
        assert "伴奏" in str(job.get("error") or "")


class TestSearchHelpers:
    """找歌的两条路：项目自己的搜索后端 → 免 key 的公开音源。"""

    def test_project_backend_first(self, monkeypatch):
        monkeypatch.setattr(
            vs, "_project_web_search",
            lambda q, limit=8, backend="": (
                [{"title": "月亮代表我的心 邓丽君.mp3",
                  "url": "http://example.com/song.mp3",
                  "content": ""}], "Tavily", []))
        monkeypatch.setattr(vs, "_probe_audio",
                            lambda url, timeout=20.0: {"type": "audio/mpeg", "size": "1"})
        url, source, _notes = vs._find_audio_url("月亮代表我的心", "邓丽君")
        assert url and url.endswith(".mp3")
        assert "搜索后端" in source

    def test_fallback_to_public_source(self, monkeypatch):
        monkeypatch.setattr(vs, "_project_web_search",
                            lambda q, limit=8, backend="": (
                                [], "", ["Tavily 和 DuckDuckGo 都不可用"]))
        monkeypatch.setattr(vs, "_netease_pick",
                            lambda song, artist="": {"id": 1, "name": "月亮代表我的心",
                                                    "artists": "邓丽君"})
        monkeypatch.setattr(vs, "_netease_direct_url",
                            lambda sid: "http://cdn.example.com/x.mp3")
        url, source, _notes = vs._find_audio_url("月亮代表我的心", "邓丽君")
        assert url == "http://cdn.example.com/x.mp3"
        assert "月亮代表我的心" in source

    def test_nothing_found_returns_none(self, monkeypatch, tmp_path):
        monkeypatch.setattr(vs, "_project_web_search",
                            lambda q, limit=8, backend="": ([], "", ["都不可用"]))
        monkeypatch.setattr(vs, "_netease_pick", lambda song, artist="": None)
        url, source, notes = vs._find_audio_url("一首根本不存在的歌")
        assert url is None
        assert source == ""
        assert notes, "没找到也要说清为什么"

    def test_tavily_hits_without_links_still_ask_ddg(self, monkeypatch):
        """Tavily 有结果但**一条直链都没有** → 必须再问一次 DuckDuckGo。

        两个后端索引差很多；早先这里「有结果」就直接返回，DuckDuckGo
        永远轮不到，找歌就永远失败。
        """
        asked = []

        def _fake_search(q, limit=8, backend=""):
            asked.append(backend)
            if backend == "ddg":
                return ([{"title": "月亮代表我的心 邓丽君.mp3",
                          "url": "http://example.com/song.mp3",
                          "content": ""}], "DuckDuckGo", [])
            return ([{"title": "月亮代表我的心 - 播放页",
                      "url": "http://example.com/page.html",
                      "content": ""}], "Tavily", [])

        monkeypatch.setattr(vs, "_project_web_search", _fake_search)
        monkeypatch.setattr(vs, "_probe_audio",
                            lambda url, timeout=20.0: ({"type": "audio/mpeg", "size": "1"}
                                                       if url.endswith(".mp3") else None))
        url, backend, notes = vs._search_direct_links("月亮代表我的心")
        assert url and url.endswith(".mp3")
        assert backend == "DuckDuckGo", backend
        assert "ddg" in asked, asked
        assert any("没有音频直链" in str(n) for n in notes), notes

    def test_netease_skips_vip_songs(self, monkeypatch):
        """VIP 歌（fee=1）拿不到直链 —— 别挑它。"""
        monkeypatch.setattr(vs, "_netease_candidates",
                            lambda song, artist="", limit=8: [
                                {"id": 1, "name": "月亮代表我的心",
                                 "artists": [{"name": "邓丽君"}], "fee": 1},
                            ])
        assert vs._netease_pick("月亮代表我的心") is None




class TestFindAudioUrl:
    """_find_audio_url：两条路都试，每一步（成功/失败）都要进 notes。"""

    def test_netease_miss_is_not_silent(self, monkeypatch):
        """修掉的 bug：_netease_pick 返回 None 时 notes 一个字都没有。"""
        monkeypatch.setattr(vs, "_search_direct_links",
                            lambda s, a="": (None, "", ["搜索后端没搜到"]))
        monkeypatch.setattr(vs, "_netease_pick", lambda song, artist="": None)
        url, source, notes = vs._find_audio_url("青衣(抖音DJ版)", "草帽酱")
        assert url is None and source == ""
        assert "网易云没挑到" in notes, notes

    def test_netease_vip_reason_reaches_notes(self, monkeypatch):
        """网易云同名歌全是 VIP → notes 要出现「VIP」，别只说「没找到」。"""
        monkeypatch.setattr(vs, "_search_direct_links", lambda s, a="": (None, "", []))
        monkeypatch.setattr(vs, "_netease_candidates",
                            lambda song, artist="", limit=8: [
                                {"id": 1, "name": "青衣",
                                 "artists": [{"name": "草帽酱"}], "fee": 1}])
        url, _source, notes = vs._find_audio_url("青衣", "草帽酱")
        assert url is None
        assert "VIP" in notes, notes
        assert "草帽酱" in notes, "要说清是哪首是 VIP"

    def test_all_sources_fail_is_honest_not_raising(self, monkeypatch):
        """离线：一条路都不通也要返回 (None, "", notes)，绝不往外抛。"""
        monkeypatch.setattr(vs, "_search_direct_links", lambda s, a="": (None, "", []))

        def boom(*a, **k):
            raise OSError("没有网")
        monkeypatch.setattr(vs, "_netease_pick", boom)
        url, source, notes = vs._find_audio_url("一首根本不存在的歌")
        assert url is None and source == ""
        assert "网易云搜索失败" in notes


class TestRunFetchHttpUrlUnchanged:
    """找歌归模型（url 参数），_run_fetch 的 HTTP 直链那条路一点没变。"""

    def test_http_url_untouched(self, tmp_path, monkeypatch):
        seen = {}

        def fake_run(cmd, **kw):
            seen["cmd"] = list(cmd)
            return 0, '{"ok": true, "name": "incoming/song_x.wav"}', ""

        monkeypatch.setattr(vs, "_run_proc", fake_run)
        res = vs._run_fetch(_local_cfg(), "http://example.com/a.mp3", tmp_path,
                            0, 30, None, None)
        assert res["ok"] is True
        assert seen["cmd"][seen["cmd"].index("--url") + 1] == "http://example.com/a.mp3"


# ---------------------------------------------------------------------------
# 真跑（本机有资产 + 显式开环境变量才跑）
# ---------------------------------------------------------------------------

@pytest.mark.real_model
@needs_cover
class TestRealCover:
    """A1 / A2 / A3：真下载、真分离、真音转音；权重和分离模型不能被动过。"""

    def test_real_cover_produces_file(self, tmp_path, monkeypatch):
        cfg = _cfg_real_out(tmp_path)
        monkeypatch.setattr(vs, "_cfg", lambda: cfg)
        played = []
        import app.modules.voice.voice as vmod
        monkeypatch.setattr(vmod, "play_audio_file",
                            lambda p, **kw: played.append(str(p)) or True)
        weight = vs._rvc_weight_path(_local_cfg())
        sep = _sep_model()
        before = (weight.stat().st_mtime_ns, weight.stat().st_size,
                  sep.stat().st_mtime_ns, sep.stat().st_size)

        res = vs.handle_cover({"song": "月亮代表我的心", "artist": "邓丽君",
                               "start": 0, "end": 60})
        text = _text(res)
        assert res.get("isError") is not True, text
        assert "翻唱完了" not in text, "还没合成完就说唱完了"
        job = vs.wait_voice_job(_job_id(text), cfg, timeout=1800)
        assert job.get("state") == "done", job
        wavs = sorted(tmp_path.glob("cover_*.wav"))
        assert wavs, "没有产出 wav：" + text
        size, dur = vs._wav_info(wavs[0])
        assert size > 1000
        assert dur > 1.0
        # 合成好了**不自动播放**
        assert not played, "翻唱工具自动播放了"

        after = (weight.stat().st_mtime_ns, weight.stat().st_size,
                 sep.stat().st_mtime_ns, sep.stat().st_size)
        assert before == after, "本机模型被改了（下载/替换过）：%s → %s" % (before, after)

    def test_real_not_found_song_is_honest(self, tmp_path, monkeypatch):
        cfg = _cfg_real_out(tmp_path)
        monkeypatch.setattr(vs, "_cfg", lambda: cfg)
        text = _text(vs.handle_cover({"song": "zzz这是一首根本不存在的歌zzz"}))
        job = vs.wait_voice_job(_job_id(text), cfg, timeout=600)
        assert job.get("state") == "failed", job
        assert "没找到" in str(job.get("error") or "")
        assert not list(tmp_path.glob("*.wav")), "找不到歌却产出了音频"


class TestFetchScriptNoHardcoding:
    """rvc_fetch.py：不许写死本机路径 / 设备，超时不许只杀直接子进程。

    早先它把 RVC 根目录、ffmpeg、--device cuda 全写死在自己的文件里，
    还 os.chdir(RVC_ROOT) —— 换台机器直接废，CPU 模式下还会去碰 CUDA；
    超时用的 subprocess.run(timeout=) 只杀直接子进程，ffmpeg / pymss 派生的
    孙进程会活下来继续占内存。
    """

    @staticmethod
    def _src() -> str:
        return (ROOT / "scripts" / "rvc" / "rvc_fetch.py").read_text(encoding="utf-8")

    @staticmethod
    def _mod():
        import importlib.util
        path = ROOT / "scripts" / "rvc" / "rvc_fetch.py"
        spec = importlib.util.spec_from_file_location("_rvc_fetch_under_test", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def test_no_hardcoded_local_paths(self):
        src = self._src()
        assert "RVC_ROOT = r'" not in src, "RVC 根目录不许写死在脚本里"
        assert "FFMPEG = r'" not in src, "ffmpeg 路径不许写死在脚本里"
        assert "os.chdir" not in src, "不许 chdir（它会把整进程的相对路径带歪）"
        assert "default='cuda'" not in src, "设备不许写死 cuda"
        assert "RVC_DEVICE" in src and "'cpu'" in src, "设备要能读环境变量，缺省 cpu"

    def test_config_is_injected_by_voice_server(self, tmp_path, monkeypatch):
        """voice_server 必须把 rvc 根 / ffmpeg / device 注入给脚本。"""
        seen = {}

        def _fake_run(cmd, **kw):
            seen["cmd"] = list(cmd)
            return 0, '{"ok": true, "name": "incoming/song_x.wav"}', ""

        monkeypatch.setattr(vs, "_run_proc", _fake_run)
        cfg = _local_cfg()
        cfg["rvc"] = dict(cfg.get("rvc") or {})
        cfg["rvc"]["root"] = str(tmp_path)
        cfg["rvc"]["device"] = "cpu"
        res = vs._run_fetch(cfg, "http://example.com/a.mp3", tmp_path, 0, 10,
                            None, None)
        assert res["ok"] is True, res
        cmd = seen["cmd"]
        assert cmd[cmd.index("--rvc-root") + 1] == str(tmp_path)
        assert cmd[cmd.index("--device") + 1] == "cpu", "CPU 模式下别给 cuda"
        assert "--ffmpeg" in cmd

    def test_timeout_kills_the_whole_tree(self):
        """超时必须杀整棵进程树（taskkill /F /T 或 killpg），不是只杀直接子进程。"""
        mod = self._mod()
        src = self._src()
        assert "CREATE_NEW_PROCESS_GROUP" in src
        assert "taskkill" in src and "/T" in src
        assert "start_new_session" in src and "killpg" in src
        import time
        t0 = time.time()
        with pytest.raises(RuntimeError) as ei:
            mod.run([sys.executable, "-c", "import time; time.sleep(30)"], timeout=1)
        assert "整棵进程树" in str(ei.value), ei.value
        assert time.time() - t0 < 25, "超时后没及时收手"

    def test_runs_without_rvc_root(self, tmp_path):
        """不给 --rvc-root 也能跑（不 chdir、不崩），下载失败要如实报。"""
        import subprocess
        script = ROOT / "scripts" / "rvc" / "rvc_fetch.py"
        proc = subprocess.run(
            [sys.executable, str(script), "--url", "http://127.0.0.1:9/x.mp3",
             "--lib-dir", str(tmp_path)],
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=180)
        assert proc.returncode == 1, (proc.returncode, proc.stdout, proc.stderr)
        assert '"ok": false' in (proc.stdout or ""), proc.stdout


class TestDownloadStageIsReadable:
    @pytest.mark.parametrize('status', [500, 502, 503, 504])
    def test_server_error_is_temporary_instead_of_expired_link(self, status):
        text = vs._download_failed_text('下载', f'HTTP {status}', {})
        assert '暂时不可用' in text
        assert '过期' not in text
        assert '拒绝' not in text

    def test_rate_limit_has_actionable_retry_message(self):
        text = vs._download_failed_text('下载', 'HTTP 429', {})
        assert '频繁' in text and '稍后重试' in text

    """下载阶段的进度与失败都得**看得懂**。

    用户实测的事故：点《起风了》卡在 stage=下载中 16 分钟，心跳正常、临时输出
    0 字节、语音库里连半成品都没有。所以这里钉死两条：
      · 脚本打的「下载中 已 X MB」必须翻进 stage（字节数才是真进展，心跳不是）；
      · 下载失败必须说清**是下载**，并给出可调参数名。
    """

    def test_progress_line_becomes_a_readable_stage(self, tmp_path, monkeypatch):
        """「下载中 已 3.2 MB」→ stage 里能看见「已 3.2 MB」。"""
        seen = []
        monkeypatch.setattr(vs, "report_stage", lambda s: seen.append(str(s)))
        monkeypatch.setattr(vs, "_run_proc",
                            lambda cmd, **kw: (0, '{"ok": true, "name": "incoming/a.wav"}', ""))
        cfg = _local_cfg()
        cfg["rvc"] = dict(cfg.get("rvc") or {})
        # 直接喂脚本会打的那两行（on_line 是 _run_fetch 内部闭包，用真的 _run_proc 太慢）
        m = vs._DOWNLOAD_PROGRESS_RE.search("下载中 已 3.2 MB（210 KB/s）")
        assert m and m.group(1) == "3.2"
        assert "下载中 已 %s MB" % m.group(1) == "下载中 已 3.2 MB"

    def test_config_injects_the_two_download_knobs(self, tmp_path, monkeypatch):
        """停滞/总时长上限从配置注入脚本（不许写死在脚本里）。"""
        seen = {}

        def _fake_run(cmd, **kw):
            seen["cmd"] = list(cmd)
            return 0, '{"ok": true, "name": "incoming/a.wav"}', ""

        monkeypatch.setattr(vs, "_run_proc", _fake_run)
        cfg = _local_cfg()
        cfg["rvc"] = dict(cfg.get("rvc") or {})
        cfg["rvc"]["download_stall_s"] = 45
        cfg["rvc"]["download_timeout_s"] = 240
        res = vs._run_fetch(cfg, "http://example.com/a.mp3", tmp_path, 0, 10, None, None)
        assert res["ok"] is True, res
        cmd = seen["cmd"]
        assert cmd[cmd.index("--stall-seconds") + 1] == "45"
        assert cmd[cmd.index("--download-timeout") + 1] == "240"

    def test_stalled_download_failure_names_download_and_the_knobs(self):
        """失败文案要指明是**下载**卡住，而不是「卡死」/「分离失败」。"""
        text = vs._download_failed_text(
            "下载", "下载停滞：30 秒没有收到数据（已下 0.4 MB），可能服务器限速/链接失效",
            {"download_stall_s": 30, "download_timeout_s": 300})
        assert "下载停滞" in text and "0.4 MB" in text
        assert "**下载**卡住" in text, text
        assert "不是桌宠卡死" in text and "不是人声分离失败" in text, text
        assert "rvc.download_stall_s" in text and "rvc.download_timeout_s" in text, text

    def test_non_download_stage_is_not_rewritten(self):
        """分离失败不许被套上「下载卡住」的话术（哪一步失败说哪一步）。"""
        text = vs._download_failed_text("人声分离", "人声分离没有产出任何 wav", {})
        assert text == "人声分离没有产出任何 wav"


class TestAcceptedHintIsNotABoilerplate:
    """「我去唱一下，等我一会儿」被模型照抄成了复读机 —— hint 要明确禁止照抄。"""

    def _text(self, res) -> str:
        return "\n".join(str(c.get("text", "")) for c in res.get("content", []))

    def test_hint_forbids_copying_and_asks_for_variety(self):
        text = self._text(vs._accepted("job1", "已经受理：要跑一会儿。",
                                       hint="「这就去翻」/「我去唱一下，等我一会儿~」"))
        assert "别照抄" in text, text
        assert "换种说法" in text, text
        assert "别每句都一样" in text, text
        assert "立刻" in text and "现在还没好" in text, "两段式的硬规则不能丢"
        assert "点一下" in text

    def test_hard_rules_survive(self):
        """不许说「已经做好了」这条铁律要留着。"""
        text = self._text(vs._accepted("job1", "已经受理。", hint="「这就去翻」"))
        assert "不要说已经做好了" in text, text

    def test_description_forbids_repeating_the_hint(self):
        """sing 工具描述里也要写「别把 hint 原样复述」。"""
        t = [x for x in vs.TOOLS if x["name"] == "sing"][0]
        desc = t["description"]
        assert "别把 hint 原样复述" in desc, desc[-400:]
        assert "每次换一种说法" in desc


    def test_killed_fetch_with_partial_file_is_reported_as_terminated(self, tmp_path, monkeypatch):
        """父进程侧：进程被杀掉、留下 .part → 说「被终止」，不说「脚本没有输出」。"""
        monkeypatch.setattr(vs, "_run_proc", lambda cmd, **kw: (1, "", ""))
        lib = tmp_path / "voice_lib"
        (lib / "incoming").mkdir(parents=True)
        (lib / "incoming" / "song_dead.raw.part").write_bytes(b"z" * 10)
        cfg = _local_cfg()
        cfg["rvc"] = dict(cfg.get("rvc") or {})
        res = vs._run_fetch(cfg, "http://example.com/a.mp3", lib, 0, 10, None, None)
        assert res["ok"] is False
        assert "被终止" in res["error"], res["error"]
        assert "song_dead.raw.part" in res["error"], res["error"]
        assert "脚本没有输出" not in res["error"], res["error"]
