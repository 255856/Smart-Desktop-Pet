"""桌面宠物主入口（启动横幅 + Ollama 自动检测 + Dashboard 一键启动）。"""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
import threading
import time
import urllib.request
from pathlib import Path

# 必须在 import torch / faster_whisper / Qt 之前设：
# OMP_NUM_THREADS=1：避免 torch OpenMP 与 Qt 线程冲突导致 c10.dll 初始化失败
# KMP_DUPLICATE_LIB_OK=TRUE：避免 Intel MKL 重复加载报错
# KMP_WARNINGS=0：屏蔽 KMP 警告噪音
os.environ.setdefault("OMP_NUM_THREADS", "1")
os.environ.setdefault("KMP_DUPLICATE_LIB_OK", "TRUE")
os.environ.setdefault("KMP_WARNINGS", "0")

# 关键顺序：ctranslate2 必须在 PyQt5 **之前** import。
# 实测（Windows / RTX 4060）：Qt 先加载时，ctranslate2 的 OpenMP DLL 与 Qt 冲突，
# 之后 WhisperModel(...) 构造会永久卡死（30s+ 无响应）；
# ctranslate2 先加载则全链路 <1s。ctranslate2 import 仅 ~0.1s，代价可忽略。
try:
    import ctranslate2  # noqa: F401
except Exception:  # noqa: BLE001
    pass

# 否则 PyQtWebEngine 在 headless 下会警告 "Please set Qt::AA_ShareOpenGLContexts"
try:
    from PyQt5.QtCore import Qt as _Qt
    from PyQt5.QtCore import QCoreApplication as _QCA
    _QCA.setAttribute(_Qt.AA_ShareOpenGLContexts, True)
except Exception:  # noqa: BLE001
    pass


# Chromium(WebEngine) 启动参数：GPU 加速 + 身份瘦身（少进程 / 少后台任务）。
# 详见 app/core/webengine_env.py（与 scripts/measure_startup_cost.py 共用同一份，
# 否则测量的数据与真实运行不可比）。
from .core.webengine_env import configure_webengine_env  # noqa: E402

configure_webengine_env()

try:
    import faster_whisper  # noqa: F401
except Exception:  # noqa: BLE001
    pass


from .core.qt_compat import QApplication, QIcon, QTimer
from .core.config import load_config
from .voice.characters import apply_character, list_characters
from .ui.pet_window import PetWindow
from .animation.motion import MotionController
from .voice.voice import TTS
from .engine.state_manager import StateManager
from .brain.brain_controller import BrainController
from .ui.ui_controller import UIController

log = logging.getLogger(__name__)


#  启动横幅


from app.core.terminal import Banner as _Banner


#  Ollama 自动检测


def detect_ollama(timeout: float = 1.5) -> dict | None:
    """探测本机 Ollama 是否运行。

    Returns:
        {"base_url": "http://127.0.0.1:11434/v1", "models": [...]}
        或 None（未运行 / 未安装）
    """
    base = "http://127.0.0.1:11434"
    try:
        req = urllib.request.Request(f"{base}/api/tags", method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            import json
            data = json.loads(resp.read().decode("utf-8"))
            models = [m.get("name", "") for m in data.get("models", [])]
            return {"base_url": f"{base}/v1", "models": models}
    except Exception:
        return None


#  解析参数


def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="桌面宠物")
    p.add_argument("--config", default="config.yaml", help="配置文件路径")
    p.add_argument("--character", default=None, help="角色目录名")
    p.add_argument("--reset-state", action="store_true",
                   help="启动时忽略存档，重新开局")
    p.add_argument("--no-banner", action="store_true",
                   help="关闭启动横幅（纯日志输出）")
    p.add_argument("--with-dashboard", action="store_true",
                   help="（控制台后台服务默认就会起；这个参数只额外打开浏览器）")
    p.add_argument("--no-dashboard", action="store_true",
                   help="**不**启动控制台后台服务 (http://127.0.0.1:8766)")
    return p.parse_args()


def _resolve_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


def _get_meipass() -> Path | None:
    if getattr(sys, "_MEIPASS", None):
        return Path(sys._MEIPASS)
    return None


def _find_resource_dir(root: Path, meipass: Path | None) -> Path | None:
    if meipass is not None:
        p1 = meipass / "assets"
        if p1.is_dir() and (p1 / "sprites").is_dir():
            return p1
    p2 = root / "assets"
    if p2.is_dir() and (p2 / "sprites").is_dir():
        return p2
    return None


def _get_assets_root() -> Path | None:
    return _find_resource_dir(_resolve_root(), _get_meipass())


def _ensure_config(root: Path) -> None:
    import shutil
    cfg_path = root / "config.yaml"
    if cfg_path.is_file():
        return
    src = root / "config.example.yaml"
    if src.is_file():
        shutil.copy2(src, cfg_path)
        log.info("首次运行：已复制 config.yaml → %s", cfg_path)
        return
    meipass = _get_meipass()
    if meipass is not None:
        src2 = meipass / "config.example.yaml"
        if src2.is_file():
            shutil.copy2(src2, cfg_path)
            log.info("首次运行：已复制 config.yaml（来自打包资源） → %s", cfg_path)
            return
    log.warning("config.example.yaml 不存在，将使用默认配置")


def _apply_settings_overrides(cfg, cfg_path: Path) -> None:
    """设置面板保存的 renderer / 水印开关优先于 config.yaml。

    规则：cfg.yaml 里**显式写出**时，cfg.yaml 优先（用户改文件就生效）；
    cfg.yaml 没写或被注释，保持 settings.json 的值。
    """
    import yaml as _yaml
    from app.core.settings_store import SettingsStore
    try:
        _yaml_raw = {}
        if Path(cfg_path).is_file():
            with Path(cfg_path).open("r", encoding="utf-8") as _f:
                _yaml_raw = _yaml.safe_load(_f) or {}
        _pet_yaml = (_yaml_raw.get("pet") or {}) if isinstance(_yaml_raw, dict) else {}

        _yaml_has_renderer = (
            "renderer" in _pet_yaml and _pet_yaml["renderer"] in ("sprite", "live2d")
        )
        _sstore = SettingsStore()
        _saved_r = _sstore.get("renderer", None)
        if _yaml_has_renderer:
            if _saved_r and _saved_r != cfg.pet.renderer:
                log.info("以 config.yaml 为准 (%s)，忽略 settings.json 中的 %s",
                         cfg.pet.renderer, _saved_r)
        else:
            if _saved_r in ("sprite", "live2d"):
                cfg.pet.renderer = _saved_r

        _live2d_yaml = (_yaml_raw.get("pet") or {}).get("live2d") or {}
        _yaml_has_hw = "hide_watermark" in _live2d_yaml
        _saved_hw = _sstore.get("hide_watermark", None)
        if _yaml_has_hw:
            if _saved_hw is not None and _saved_hw != cfg.pet.live2d.hide_watermark:
                log.info("Live2D 水印：以 config.yaml 为准 (%s)，忽略 settings.json",
                         cfg.pet.live2d.hide_watermark)
        else:
            if _saved_hw is not None:
                cfg.pet.live2d.hide_watermark = bool(_saved_hw)
    except Exception:
        log.debug("settings overrides 应用失败，沿用 cfg.yaml", exc_info=True)


def _build_tts(cfg, root: Path) -> TTS:
    # 启动时应用设置面板保存的 TTS 配置（settings.json 优先于 config.yaml）
    try:
        from app.core.settings_store import SettingsStore
        _store = SettingsStore(root / "settings.json")
        _e = _store.get("tts_engine", None)
        if _e:
            cfg.character.tts_engine = str(_e)
        _mv = _store.get("minimax_voice_id", None)
        if _mv is not None:
            cfg.character.minimax_voice_id = str(_mv)
        _gu = _store.get("gptsovits_url", None)
        if _gu:
            cfg.character.gptsovits_url = str(_gu)
        _gr = _store.get("gptsovits_ref_audio", None)
        if _gr:
            cfg.character.gptsovits_ref_audio = str(_gr)
        _gp = _store.get("gptsovits_prompt_text", None)
        if _gp is not None:
            cfg.character.gptsovits_prompt_text = str(_gp)
        cfg.character.voice_service_enabled = bool(_store.get("voice_service_enabled", cfg.character.voice_service_enabled))
        _te = _store.get("tts_enabled", None)
        if _te is not None:
            cfg.character.tts_enabled = bool(_te)
        _cv = _store.get("current_voice", None)
        if _cv:
            cfg.character.current_voice = str(_cv)
    except (OSError, ValueError, KeyError, TypeError) as e:
        log.debug("ignored: %s", e)
    tts_cache = root / "assets" / "tts_cache"
    from app.core.config import add_local_voice_profiles
    add_local_voice_profiles(cfg.character, root)
    if not cfg.character.voice_service_enabled:
        tts = TTS(cache_dir=tts_cache)
        tts.set_service_enabled(False)
        return tts
    engine = getattr(cfg.character, "tts_engine", "edge")
    if engine == "gptsovits":
        # 方案 B：本地 GPT-SoVITS（完全免费，需先启动本地 api_v2 服务）
        from app.voice.gptsovits_tts import GPTSoVITSTTS
        # 面板里手填的参考音频/参考文本优先 —— 之前一律被 voices profile 覆盖，
        # 面板那两个框等于白填。profile 只在面板没填全时兜底补齐。
        _ref = getattr(cfg.character, "gptsovits_ref_audio", "") or ""
        _pt = getattr(cfg.character, "gptsovits_prompt_text", "") or ""
        if not (_ref and _pt):
            _av = cfg.character.active_voice()
            if _av is not None:
                _ref = _ref or _av.ref_audio
                _pt = _pt or _av.prompt_text
        tts = GPTSoVITSTTS(
            url=getattr(cfg.character, "gptsovits_url", "http://127.0.0.1:9880"),
            ref_audio=_ref,
            prompt_text=_pt,
            cache_dir=tts_cache,
        )
        log.info("TTS 引擎：GPT-SoVITS 本地（%s）", tts.url)
    elif engine == "minimax":
        # 方案 A：MiniMax 声音克隆（样本目录配置后启动时自动克隆，
        # 样本指纹未变则跳过；失败自动回退 edge-tts，不影响启动）
        from app.voice import minimax_tts as _mm
        from app.core.settings_store import SettingsStore as _Store
        api_key = (getattr(cfg.character, "minimax_api_key", "")
                   or getattr(cfg.llm, "api_key", ""))
        voice_id = _mm.normalize_voice_id(
            getattr(cfg.character, "minimax_voice_id", "")
            or cfg.character.tts_voice)
        base_url = getattr(cfg.llm, "base_url", "https://api.minimaxi.com/v1")
        samples_src = getattr(cfg.character, "minimax_samples", "")
        if samples_src and not Path(samples_src).is_absolute():
            samples_src = str(root / samples_src)
        if samples_src and voice_id:
            try:
                if _mm.ensure_voice_cloned(
                        api_key, voice_id, samples_src, base_url,
                        getattr(cfg.character, "minimax_group_id", ""),
                        marker_store=_Store()):
                    log.info("TTS: 声音克隆完成，音色=%s", voice_id)
            except Exception as e:  # noqa: BLE001
                log.warning("TTS: 自动声音克隆失败（%s），本次回退 edge-tts", e)
                engine = "edge"
        if engine == "minimax":
            from app.voice.minimax_tts import MiniMaxTTS
            tts = MiniMaxTTS(
                api_key=api_key,
                voice_id=voice_id,
                base_url=base_url,
                model=getattr(cfg.character, "minimax_model", "speech-01-turbo"),
                group_id=getattr(cfg.character, "minimax_group_id", ""),
                cache_dir=tts_cache,
            )
            log.info("TTS 引擎：MiniMax 声音克隆 voice_id=%s", tts.voice)
        else:
            tts = TTS(voice=cfg.character.tts_voice or "zh-CN-XiaoxiaoNeural",
                      cache_dir=tts_cache)
    else:
        tts = TTS(voice=cfg.character.tts_voice or "zh-CN-XiaoxiaoNeural",
                  cache_dir=tts_cache)
    from app.voice.service import voice_service_enabled
    tts.service_enabled_fn = lambda: voice_service_enabled(root, default=cfg.character.voice_service_enabled)
    tts.set_enabled(cfg.character.tts_enabled)
    return tts


#  Dashboard 进程管理


# 本地服务端口：纯静态 Live2D Demo（主入口，8765）与 FastAPI Agent Trace（开发者，8766）
DEMO_PORT = 8765
TRACE_PORT = 8766


def start_demo_subprocess(root: Path, port: int = DEMO_PORT) -> int | None:
    """后台启动纯静态 Live2D Demo（docs/demo/serve.py）。

    返回 PID（新启动）/ -1（端口已有服务）/ None（文件缺失或启动失败）。
    """
    import subprocess
    serve = root / "docs" / "demo" / "serve.py"
    if not serve.is_file():
        log.warning("Demo 服务脚本不存在：%s", serve)
        return None
    if _port_listening(port):
        return -1
    log_file = root / "data" / "demo.log"
    log_file.parent.mkdir(parents=True, exist_ok=True)
    try:
        proc = subprocess.Popen(
            [sys.executable, str(serve), "--port", str(port),
             "--root", str(root)],
            cwd=str(root),
            stdout=open(log_file, "ab"),
            stderr=subprocess.STDOUT,
            creationflags=(subprocess.DETACHED_PROCESS
                           | subprocess.CREATE_NO_WINDOW
                           if os.name == "nt" else 0),
        )
        return proc.pid
    except Exception as e:  # noqa: BLE001
        log.warning("Demo 启动失败：%s", e)
        return None


def memory_sidecar_url() -> str:
    """记忆 sidecar 的地址（面板跟主进程读同一份口径）。"""
    from app.brain.memory_client import default_base_url
    return default_base_url()


def start_dashboard_subprocess(root: Path, port: int = TRACE_PORT,
                              pet_control_url: str = "") -> int | None:
    """后台启动 FastAPI Agent Trace 进程，返回 PID 或 None。"""
    import subprocess
    log_file = root / "data" / "dashboard.log"
    log_file.parent.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, "-m", "app.web.dashboard",
           "--port", str(port),
           "--trace-db", str(root / "data" / "traces.db"),
           "--sidecar-url", memory_sidecar_url()]
    if pet_control_url:
        # 桌宠进程的控制端口 —— 控制台改设置要靠它实时驱动桌宠
        cmd += ["--pet-control-url", pet_control_url]
    try:
        proc = subprocess.Popen(
            cmd,
            cwd=str(root),
            stdout=open(log_file, "ab"),
            stderr=subprocess.STDOUT,
            creationflags=(subprocess.DETACHED_PROCESS
                           | subprocess.CREATE_NO_WINDOW
                           if os.name == "nt" else 0),
        )
        return proc.pid
    except Exception as e:  # noqa: BLE001
        log.warning("Dashboard 启动失败：%s", e)
        return None


def _port_listening(port: int) -> bool:
    """端口是否已有服务监听。"""
    import socket
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


# TTS 服务「拉起中」的进程级互斥。
# 逐句 TTS 是「每句一个线程」，api_v2 挂掉时所有线程会同时撞 ConnectError。
# 靠 _port_listening 守卫不住（新服务要 ~30 秒加载模型，期间端口一直关着），
# 所以这里用锁 + 时间戳保证同一时间只有一个线程真的去拉起服务。
_TTS_API_START_LOCK = threading.Lock()
_TTS_API_START_AT = 0.0          # 上次发起拉起的时间戳（0 = 没在拉起）
_TTS_API_START_TIMEOUT = 120.0   # 超过这么久还没起来，允许再拉一次


def start_tts_api_subprocess(root: Path, port: int = 9880) -> int | None:
    """后台启动 GPT-SoVITS TTS 服务（api_v2），返回 PID 或 None。

    整合包目录不存在 → None；端口已有服务（含本函数或手动启动）→ -1。
    服务与桌宠进程解耦：桌宠退出后服务保留，下次启动秒就绪。

    并发保护：主动发言/逐句 TTS 是「每句一个线程」，api_v2 挂掉时所有线程
    会在同一毫秒窗口内一起撞上 ConnectError。原来每个线程都独立调本函数，
    而下面的 _port_listening 检查是 TOCTOU（新服务要 ~30 秒加载模型，
    期间端口一直是关的）→ 会同时拉起 N 个 api_v2 进程，每个都加载数 GB 模型。
    现在用进程级锁 + 时间戳保证同一时间只有一个线程去拉起，
    其余线程直接返回 -1（表示「已经在拉起，别重复来」）。
    """
    from app.voice.service import voice_service_enabled
    if not voice_service_enabled(root):
        return None
    global _TTS_API_START_AT
    import subprocess
    import time as _time
    pkg_dir = root / "GPT-SoVITS-v2pro-20250604-nvidia50"
    runtime_py = pkg_dir / "runtime" / "python.exe"
    if not runtime_py.is_file():
        log.info("GPT-SoVITS 整合包不存在（%s），跳过 TTS 服务启动", pkg_dir)
        return None
    if _port_listening(port):
        # 服务已经在跑（或者已经起来了）→ 复位标志
        with _TTS_API_START_LOCK:
            _TTS_API_START_AT = 0.0
        return -1
    now = _time.time()
    with _TTS_API_START_LOCK:
        if (_TTS_API_START_AT
                and (now - _TTS_API_START_AT) < _TTS_API_START_TIMEOUT):
            log.info("TTS 服务正在拉起中（%.0f 秒前发起），跳过重复启动",
                     now - _TTS_API_START_AT)
            return -1
        _TTS_API_START_AT = now
    log_file = root / "data" / "tts_api.log"
    log_file.parent.mkdir(parents=True, exist_ok=True)
    try:
        proc = subprocess.Popen(
            [str(runtime_py), "api_v2.py", "-a", "127.0.0.1", "-p", str(port),
             "-c", "GPT_SoVITS/configs/tts_infer.yaml"],
            cwd=str(pkg_dir),
            stdout=open(log_file, "ab"),
            stderr=subprocess.STDOUT,
            creationflags=(subprocess.DETACHED_PROCESS
                           | subprocess.CREATE_NO_WINDOW
                           if os.name == "nt" else 0),
        )
        return proc.pid
    except Exception as e:  # noqa: BLE001
        with _TTS_API_START_LOCK:
            _TTS_API_START_AT = 0.0
        log.warning("TTS 服务启动失败：%s", e)
        return None


def wait_dashboard_ready(port: int = DEMO_PORT, timeout: float = 8.0) -> bool:
    """等待 Dashboard 在 :port 监听起来。"""
    import socket
    import time
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return True
        except OSError:
            time.sleep(0.2)
    return False


def open_in_browser(url: str) -> None:
    """打开默认浏览器到 url（Windows/macOS/Linux）。"""
    import webbrowser
    try:
        webbrowser.open(url)
    except Exception as e:  # noqa: BLE001
        log.warning("打开浏览器失败：%s", e)


def open_dashboard_in_browser(port: int, page: str = "") -> None:
    from app.core.dashboard_browser import reuse_dashboard
    base_url = f"http://127.0.0.1:{port}"
    if not reuse_dashboard(base_url, page):
        open_in_browser(base_url + ("#" + page if page else ""))


#  App 主类


def _config_error_summary(e: BaseException) -> str:
    """把配置加载异常压成一句人话（尽量带行列号）。

    yaml 的 str(e) 首行往往是 "while parsing a flow sequence" 这种
    内部术语，真正有用的是 problem + problem_mark（行/列）。
    pydantic 的 ValidationError 则要取第一条 error 的字段名。
    """
    # yaml 语法错误
    problem = getattr(e, "problem", None)
    if problem:
        mark = getattr(e, "problem_mark", None)
        where = f"（第 {mark.line + 1} 行，第 {mark.column + 1} 列）" if mark else ""
        ctx = getattr(e, "context", None)
        ctx = f"，{ctx}" if ctx else ""
        return f"{problem}{ctx}{where}"
    # pydantic 字段校验错误
    errors = getattr(e, "errors", None)
    if callable(errors):
        try:
            errs = errors()
            if errs:
                first = errs[0]
                loc = ".".join(str(x) for x in (first.get("loc") or ())) or "配置"
                return f"字段「{loc}」不合法：{first.get('msg', '')}"
        except Exception:  # noqa: BLE001
            pass
    first_line = str(e).strip().splitlines()
    return first_line[0] if first_line else type(e).__name__


class App:
    """聚合所有资源 + 组装各控制器。"""

    def __init__(self, args: argparse.Namespace, banner: _Banner) -> None:
        root = _resolve_root()
        self.root = root
        self.banner = banner

        banner.section("① 加载配置")
        _ensure_config(root)

        cfg_path = Path(args.config)
        if not cfg_path.is_absolute():
            cfg_path = root / cfg_path
        try:
            cfg = load_config(cfg_path)
        except Exception as e:  # noqa: BLE001
            # 配置是上手第一步要手改的文件（填 api_key），一个多余空格 /
            # 制表符就会让整个桌宠起不来。不能只抛裸 traceback 给用户。
            hint = (f"配置文件：{cfg_path}\n"
                    f"原因：{_config_error_summary(e)}\n\n"
                    f"怎么修：\n"
                    f"  1) 对照 {root / 'config.example.yaml'} 检查格式"
                    f"（YAML 不能用 Tab 缩进，冒号后要有空格）\n"
                    f"  2) 想重新来过：删掉该文件后重启，会自动生成默认配置")
            log.error("配置加载失败 %s: %s", cfg_path, e)
            # Banner 在非 tty（重定向 / CI / start_silent.vbs）下会自动静默，
            # 但配置错误必须无条件让用户看到，所以直接 print。
            print(f"\n✗ 配置文件有问题，桌宠无法启动\n\n{hint}\n", file=sys.stderr)
            raise SystemExit(2) from e
        if args.character:
            names = list_characters(root)
            if args.character in names:
                cfg = apply_character(cfg, args.character, root)
                banner.info(f"使用角色：{args.character}")
            else:
                banner.warn(f"--character={args.character} 不在 characters/ 下",
                            f"可用：{names}")
        self.cfg = cfg

        # LLM 配置健康度
        if cfg.has_api_key():
            banner.ok(f"LLM：{cfg.llm.model}",
                      cfg.llm.base_url[:60] + ("…" if len(cfg.llm.base_url) > 60 else ""))
        else:
            banner.warn("LLM API Key 未配置",
                        "打开设置面板填 key，或用 Ollama 本地模型")

        # 检查 Ollama
        ollama = detect_ollama()
        if ollama and ollama["models"]:
            banner.ok("检测到 Ollama", f"{len(ollama['models'])} 个模型已安装")
            # 列出常用模型（带简短说明）
            for m in ollama["models"][:5]:
                note = ""
                if "embed" in m.lower():
                    note = "  ← 可用于本地向量记忆"
                elif "r1" in m.lower():
                    note = "  ← 推理模型"
                banner.info(f"  · {m}{note}")
        else:
            banner.info("未检测到 Ollama", "https://ollama.com 安装后可走本地")

        banner.section("② 加载存档 + 状态")
        self.state_mgr = StateManager(root, cfg, args)

        banner.section("③ 初始化 TTS")
        self.tts = _build_tts(cfg, root)
        # gptsovits 引擎需要本地 api_v2 服务：自动拉起（端口已占用则复用）
        if cfg.character.voice_service_enabled and getattr(cfg.character, "tts_engine", "edge") == "gptsovits":
            tts_pid = start_tts_api_subprocess(root, port=9880)
            if tts_pid == -1:
                banner.ok("TTS 服务", "已在运行（端口 9880 复用）")
            elif tts_pid is None:
                banner.info("TTS 服务", "未找到整合包目录，语音合成不可用")
            else:
                self._tts_api_pid = tts_pid
                banner.ok("TTS 服务", f"启动中 pid={tts_pid} · 模型加载约 30 秒")
        if cfg.character.tts_enabled:
            banner.ok("TTS", f"voice={cfg.character.tts_voice}")
        else:
            banner.info("TTS 已关闭")

        # TTS 缓存自动清理：每 1 小时跑一次，删 3 天前 mp3 + 总大小 > 80MB 时清掉一半最老。
        # 之前只在 __init__ 调一次，缓存永久只增不减（实测攒到 100MB+）。
        # 注意：App 不是 QObject，所以 QTimer 不传 parent（孤儿 timer 由 Python GC 兜底），
        # 同 self._state_tick = QTimer() 的写法。
        self._tts_cache_timer = QTimer()
        self._tts_cache_timer.setInterval(3600 * 1000)   # 1 小时
        self._tts_cache_timer.timeout.connect(
            lambda: self.tts._clean_expired_cache(max_age_days=3))
        self._tts_cache_timer.start()

        banner.section("④ 桌宠窗口")
        if _FORCE_SPRITE_RENDERER:
            banner.warn("Live2D 已临时关闭",
                        "上次启动连续崩在 Live2D 创建上，本轮改用 sprite 渲染；"
                        "下次启动会自动带软渲染参数重试")
        self._asset_root = _get_assets_root()
        sprite_subdir = cfg.sprite.directory
        if self._asset_root is not None:
            sub = sprite_subdir
            if sub.startswith("assets/"):
                sub = sub[len("assets/"):]
            sprite_dir = self._asset_root / sub
        else:
            sprite_dir = root / sprite_subdir
        fallback_rel = cfg.sprite.fallback
        if self._asset_root is not None:
            fb_sub = fallback_rel
            if fb_sub.startswith("assets/"):
                fb_sub = fb_sub[len("assets/"):]
            fallback_image = self._asset_root / fb_sub
        else:
            fallback_image = root / fallback_rel
        # live2d 模型目录：支持相对路径（相对项目根解析）
        # cfg.yaml 显式值优先于 settings.json（重启生效项）
        _apply_settings_overrides(cfg, cfg_path)
        _l2d_dir = None
        if getattr(cfg, "pet", None) and getattr(cfg.pet, "live2d", None):
            _l2d_dir = Path(getattr(cfg.pet.live2d, "model_dir", "") or "")
            if _l2d_dir and not _l2d_dir.is_absolute():
                _l2d_dir = root / _l2d_dir
        self.pet = PetWindow(
            sprite_dir, fallback_image=fallback_image,
            scale=cfg.window.scale,
            always_on_top=cfg.window.always_on_top,
            # Live2D 渲染器（v3.1+）：从 cfg.pet 读取
            # 连续两次崩在创建 live2d 上时 _FORCE_SPRITE_RENDERER 会强制本轮退
            # sprite（用户至少能开得起来；下一轮再带软渲染参数重试 live2d）
            renderer_type=("sprite" if _FORCE_SPRITE_RENDERER
                           else getattr(cfg.pet, "renderer", "sprite")),
            live2d_model_dir=_l2d_dir,
            live2d_hide_watermark=bool(getattr(cfg.pet.live2d, "hide_watermark", True)),
            # 挂机随机表情（Live2D 专属，池子在模型目录 *.model.yaml）
            live2d_random_exp_cfg={
                "enabled": bool(getattr(cfg.pet.live2d, "random_expression", True)),
                "min_s": int(getattr(cfg.pet.live2d, "random_expression_min_s", 25)),
                "max_s": int(getattr(cfg.pet.live2d, "random_expression_max_s", 70)),
            },
            live2d_max_fps=int(getattr(cfg.pet.live2d, "max_fps", 30)),
            # 静置帧率（无人看时降到这个；设置面板可实时改）
            live2d_idle_fps=int(getattr(cfg.pet.live2d, "idle_fps", 12)),
            # 触发场景动作配置（按模型一份 JSON：data/live2d_scenes/<模型名>.json）
            live2d_scene_dir=root / "data" / "live2d_scenes",
            # 食物库（右键「喂食」子菜单：图片贴纸 + desc 气泡 + 状态变化）
            foods_path=root / "data" / "foods.json",
        )
        self.pet.move(cfg.window.start_x, cfg.window.start_y)
        self.pet.attach_state(self.state_mgr.state)
        # 统计动画目录（仅 sprite 模式；live2d 不加载帧图，扫描 2550 个 PNG
        # 纯属浪费，之前的「动画帧 · 2550 张」横幅有误导性——那只是数文件数）
        if getattr(cfg.pet, "renderer", "sprite") == "live2d":
            banner.info("动画帧", "sprite 模式未启用，跳过")
        else:
            sprite_count = sum(
                1 for p in sprite_dir.rglob("*.png")
                if not p.name.startswith("body_front"))
            if sprite_count > 0:
                banner.ok(f"动画帧", f"{sprite_count} 张")
            else:
                banner.info("未找到动画帧",
                            "用静态 fallback 显示")

        banner.section("⑤ 运动控制器")
        self.motion = MotionController(
            get_window=lambda: self.pet,
            screen_geometry_getter=self._compute_screen_geometry,
            animator=self.pet.animator,
            is_user_interacting=lambda: bool(
                self.pet._user_inside or self.pet._dragging),
            # live2d 不做自主移动（不走动/溜达），sprite 保持原行为
            movement_enabled=(getattr(cfg.pet, "renderer", "sprite") != "live2d"),
        )

        banner.section("⑥ 智能中枢")
        # 启动时清掉上一轮遗留的孤儿（RVC/语音推理进程）——
        # 实测见过一个卡死的 infer.cli 占 4.2 GB 一直不退（它用的是 PATH 上另一个
        # 解释器，跑不了 RVC 依赖 → 永远挂着）。这类进程不该活过桌宠那一轮。
        try:
            from app.core.orphan_cleanup import sweep_orphan_processes
            swept = sweep_orphan_processes()
            if swept:
                banner.info("清理上一轮遗留的孤儿进程 %d 个" % len(swept))
        except Exception as e:  # noqa: BLE001
            log.debug("启动清理孤儿进程失败: %s", e)
        self.brain = BrainController(
            root, cfg, self.state_mgr.state, self.state_mgr.reminders,
        )
        self.brain.set_sleeping_checker(
            lambda: self.pet.animator.is_sleeping())
        tool_count = len(self.brain.tool_registry.names()) if self.brain.tool_registry else 0
        mem_count = self.brain.memory_client.count()
        backend_label = "LangChain 1.0+" if cfg.brain.backend == "standard" else "手写 ReAct"
        banner.ok("BrainController",
                  f"{tool_count} 个工具 · {mem_count} 条记忆 · 后端={backend_label}")
        if self.brain.proactive is not None:
            banner.ok("主动行为", "已启用")
        if getattr(self.brain, "mcp_registry", None) is not None:
            banner.info("MCP 外挂工具", "已启用（server 后台启动中，完成后日志可见）")

        banner.section("⑦ UI 控制器")
        self.ui = UIController(
            root, cfg, self.state_mgr, self.pet, self.tts,
            self.brain, self.motion,
        )
        # 本地服务进程状态记录
        self._dashboard_pid: int | None = None  # FastAPI Agent Trace（TRACE_PORT）
        self._demo_pid: int | None = None        # 纯静态 Live2D Demo（DEMO_PORT）

        banner.section("⑧ 启动")
        self.state_mgr.start()
        QTimer.singleShot(50, self.motion.start)

        self._state_tick = QTimer()
        # 状态衰减对 dt 线性，30s 一次即可（按真实 dt 推进，结果与逐秒一致），大幅省电
        self._state_tick.setInterval(30000)
        self._state_tick.timeout.connect(self._state_tick_once)
        self._state_tick.start()
        # 首次先跑一次，记录 _last_tick_ts 基准
        QTimer.singleShot(1000, self._state_tick_once)

        self.state_mgr.mode_changed.connect(self._on_mode_changed)
        self.brain.connect_tool_animation(self.pet)

        # 控制台后台服务：**默认启动**（owner 要的：每次开桌宠就能在浏览器里看）
        # —— 只有显式 --no-dashboard 才不起。
        if not getattr(args, "no_dashboard", False):
            self._start_dashboard(
                open_browser=bool(getattr(args, "with_dashboard", False)))

        banner.done(f"{cfg.character.name} 已就绪 · 双击托盘图标唤起")

    def _compute_screen_geometry(self):
        return MotionController.merged_screen_geometry()

    def _state_tick_once(self) -> None:
        self.state_mgr.state_tick_once(
            is_sleeping=self.pet.animator.is_sleeping())

    def _on_mode_changed(self, old, new) -> None:
        try:
            self.pet.animator.set_idle()
        except Exception as e:  # noqa: BLE001
            log.warning("mode 切换回调异常：%s", e)

    def _start_demo(self) -> bool:
        """启动纯静态 Live2D Demo 服务并打开浏览器。"""
        port = DEMO_PORT
        pid = start_demo_subprocess(self.root, port=port)
        if pid is None:
            self.banner.fail("Live2D Demo 启动失败", "查看 data/demo.log")
            return False
        self._demo_pid = pid
        if wait_dashboard_ready(port=port, timeout=6.0):
            url = f"http://127.0.0.1:{port}/"
            self.banner.ok("Live2D Demo", url)
            QTimer.singleShot(300, lambda: open_in_browser(url))
            return True
        self.banner.warn("Live2D Demo 启动超时", "查看 data/demo.log")
        return False

    def open_demo(self) -> bool:
        """给 UI 调用的『打开 Live2D Demo』：已在跑直接打开，否则启动。"""
        port = DEMO_PORT
        if _port_listening(port):
            open_in_browser(f"http://127.0.0.1:{port}/")
            return True
        return self._start_demo()

    def _start_dashboard(self, open_browser: bool = False) -> bool:
        """启动控制台后台服务（FastAPI，端口 8766）。

        默认**只起服务、不弹浏览器**（每天开桌宠都弹网页太吵）；
        想顺手打开浏览器就带 --with-dashboard。
        """
        port = TRACE_PORT
        log.info("启动开发者控制台 (port=%d)…", port)
        control_url = getattr(self.ui, "control_url", "") if self.ui else ""
        pid = start_dashboard_subprocess(self.root, port=port,
                                         pet_control_url=control_url)
        if pid is None:
            self.banner.fail("控制台启动失败", "查看 data/dashboard.log")
            return False
        self._dashboard_pid = pid
        if wait_dashboard_ready(port=port, timeout=8.0):
            url = f"http://127.0.0.1:{port}"
            self.banner.ok("控制台", f"{url}  (pid={pid})")
            self.banner.info("浏览器已自动打开",
                            "也可用托盘菜单『控制台（开发）』随时打开")
            if open_browser:
                QTimer.singleShot(500, lambda: open_in_browser(url))
            return True
        else:
            self.banner.warn("控制台启动超时", "查看 data/dashboard.log")
            return False

    def open_dashboard(self, page: str = "") -> bool:
        """给 UI 调用的『打开控制台』：先看是否已启动，没启动就拉一个。"""
        port = TRACE_PORT
        suffix = "#" + page if page in {"today", "settings", "inbox", "memory", "voice", "runs", "health"} else ""
        import socket
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.3):
                # 已启动 —— 但可能是旧版起的（没有控制端口，设置改不了）
                control_url = getattr(self.ui, "control_url", "") if self.ui else ""
                if control_url and not self._control_port_alive(control_url):
                    log.info("控制台在跑但没连上桌宠控制端口，重启它")
                    if not self._restart_dashboard():
                        return False
                open_dashboard_in_browser(port, suffix.lstrip("#"))
                return True
        except OSError:
            pass
        # 没启动：拉一个
        if not self._start_dashboard():
            return False
        open_dashboard_in_browser(port, suffix.lstrip("#"))
        return True

    @staticmethod
    def _control_port_alive(control_url: str) -> bool:
        """桌宠控制端口通不通。"""
        import socket
        from urllib.parse import urlparse
        try:
            parsed = urlparse(control_url)
            port = int(parsed.port or 0)
            if not port:
                return False
            with socket.create_connection((parsed.hostname or "127.0.0.1", port),
                                         timeout=0.3):
                return True
        except (OSError, ValueError):
            return False

    def _restart_dashboard(self) -> bool:
        """重启控制台子进程（让它带上最新的控制端口）。"""
        if self._dashboard_pid:
            try:
                import psutil
                psutil.Process(self._dashboard_pid).terminate()
            except Exception:  # noqa: BLE001
                pass
            self._dashboard_pid = None
        # 等端口腾出来 —— 立刻重起会撞 "address already in use"
        import socket
        deadline = time.time() + 5.0
        while time.time() < deadline:
            try:
                with socket.create_connection(("127.0.0.1", TRACE_PORT),
                                             timeout=0.2):
                    time.sleep(0.2)
                    continue
            except OSError:
                break
            time.sleep(0.2)
        return self._start_dashboard()

    @property
    def state(self):
        return self.state_mgr.state

    @property
    def reminders(self):
        return self.state_mgr.reminders

    @property
    def tool_registry(self):
        return self.brain.tool_registry

    @property
    def memory(self):
        """长期记忆的读写口（sidecar 客户端 —— 记忆不在本进程里）。"""
        return self.brain.memory_client

    @property
    def proactive(self):
        return self.brain.proactive

    @property
    def settings(self):
        """设置中枢（读写 settings.json + 应用到桌宠）。"""
        return self.ui.settings

    @property
    def control_url(self) -> str:
        """桌宠控制服务地址（控制台连它改设置）。"""
        return getattr(self.ui, "control_url", "")

    @property
    def tray(self):
        return self.ui.tray

    def _chat_context(self) -> str:
        return self.brain.chat_context()

    def _on_chat_reply_ready(self, text, emotion, tts_enabled):
        self.ui._on_chat_reply_ready(text, emotion, tts_enabled)

    def _show_chat_window(self):
        self.ui._show_chat_window()

    def _show_settings(self):
        self.ui._show_settings()

    def _on_quick_chat_sent(self, text):
        self.ui._on_quick_chat_sent(text)

    def _quit(self):
        """退出入口：调 ui_controller._quit()，它会触发 aboutToQuit → 完整清理链。"""
        self.ui._quit()

    def _on_about_to_quit(self):
        """已弃用：清理统一走 ui_controller._on_about_to_quit（由 aboutToQuit 信号触发）。
        保留此方法只为向后兼容，内容转发过去。"""
        self.ui._on_about_to_quit()


#  crash.log 卫生（轮转 + 脱敏）


#: crash.log 单文件上限：超过就在下次写入前轮转成 crash.log.1（只留一份备份）
_CRASH_LOG_MAX_BYTES = 256 * 1024

#: 上一轮遗留文件做「就地脱敏」的上限；再大就只轮转不读，免得拖慢启动
_CRASH_LOG_SANITIZE_MAX_BYTES = 4 * 1024 * 1024

#: 密钥形态：本项目会出现 sk-xxx、Bearer 头、*_api_key=...、token/secret/password
_SECRET_PATTERNS = (
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-]{8,}"),
    re.compile(r"sk-[A-Za-z0-9_\-]{8,}"),
    re.compile(
        r"(?i)((?:api[_-]?key|apikey|access[_-]?token|refresh[_-]?token|auth[_-]?token|"
        r"token|secret|password|passwd|authorization)\s*[=:]\s*)"
        r"(\"[^\"]*\"|'[^']*'|[^\s,;)\]}]+)"
    ),
)

#: 带盘符的绝对路径（压缩成「…\末两段」，用户名/工程位置就不带出去了）
_WIN_ABS_PATH = re.compile(r"[A-Za-z]:[\\/][^\s\"'<>|,;:(){}\[\]]*")
#: POSIX 家目录路径（/home/xxx、/Users/xxx 同样会带出用户名）
_POSIX_HOME_PATH = re.compile(r"/(?:home|Users)/[^\s\"'<>|,;:(){}\[\]]*")

#: 路径压缩后保留的尾段数（文件名 + 上一级目录）
_PATH_KEEP_SEGMENTS = 2


def _shorten_path_token(raw: str) -> str:
    """把一条绝对路径压成「…\末两段」。"""
    parts = [seg for seg in re.split(r"[\\/]+", raw) if seg]
    if len(parts) <= _PATH_KEEP_SEGMENTS:
        return raw
    return "…\\" + "\\".join(parts[-_PATH_KEEP_SEGMENTS:])


def _sanitize_crash_text(text: str) -> str:
    """crash.log 脱敏：抹掉密钥 + 收掉本机绝对路径。

    crash.log 是会被拿去（人工 / 外部模型）看的文件，不该出现 sk-xxx 这种密钥，
    也不该把 C:/Users/<用户名>/... 这种把用户名和目录结构一起带出去的绝对路径留下。
    思路与 app/web/dashboard.py 的 _redact_secrets 一致：在落盘前先抹掉。
    """
    if not text:
        return text
    out = text
    # 先抹掉工程根目录：剩下的相对路径本来就不敏感
    try:
        root = str(_resolve_root())
    except (OSError, ValueError):
        root = ""
    for sep in (root, root.replace("\\", "/")):
        if sep:
            out = out.replace(sep + "\\", "").replace(sep + "/", "")
    # 密钥
    for pat in _SECRET_PATTERNS:
        if pat.groups >= 2:
            out = pat.sub(lambda m: m.group(1) + "***", out)
        else:
            out = pat.sub("***", out)
    # 残留的绝对路径（Python 安装目录 / Temp / 用户目录）
    out = _WIN_ABS_PATH.sub(lambda m: _shorten_path_token(m.group(0)), out)
    out = _POSIX_HOME_PATH.sub(lambda m: _shorten_path_token(m.group(0)), out)
    return out


def _rotate_crash_log(path: Path, max_bytes: int = _CRASH_LOG_MAX_BYTES) -> bool:
    """crash.log 超过 max_bytes 就轮转成 crash.log.1（只留一份备份）。"""
    try:
        if not path.is_file() or path.stat().st_size <= max_bytes:
            return False
        backup = path.with_name(path.name + ".1")
        if backup.exists():
            backup.unlink()
        path.rename(backup)
        return True
    except OSError as e:
        log.debug("crash.log 轮转失败: %s", e)
        return False


def _sanitize_crash_log_inplace(path: Path) -> bool:
    """把上一轮留下的 crash.log 就地脱敏。

    faulthandler 的转储是崩溃瞬间直接写 fd 的，那一刻没法做脱敏；能保证的下限是
    下一次启动就把这份文件洗干净（脱敏 + 轮转都排在 append 之前）。
    """
    try:
        if not path.is_file() or path.stat().st_size > _CRASH_LOG_SANITIZE_MAX_BYTES:
            return False
        raw = path.read_text(encoding="utf-8", errors="replace")
        clean = _sanitize_crash_text(raw)
        if clean == raw:
            return False
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(clean, encoding="utf-8")
        tmp.replace(path)
        return True
    except (OSError, ValueError) as e:
        log.debug("crash.log 脱敏失败: %s", e)
        return False


#  live2d 启动崩溃守卫


#: 崩溃打点文件：记着「上次进程死在创建 live2d 的哪一步」
_LIVE2D_GUARD_NAME = "live2d_boot_guard.json"

#: 连续崩到这个次数就不再试 live2d，本轮直接 sprite（先把桌面还给用户）
_LIVE2D_FORCE_SPRITE_ATTEMPTS = 2

#: 软渲染兜底 flag：第一次崩之后用 Chromium 的软件 GL 路径再试一次
_SOFTWARE_RENDER_FLAGS = (
    "--disable-gpu --disable-gpu-compositing "
    "--disable-gpu-rasterization --disable-zero-copy"
)

#: 本轮是否强制 sprite（由 _prepare_live2d_crash_fallback 置位，App.__init__ 读它）
_FORCE_SPRITE_RENDERER = False

#: Job 句柄必须由模块级持有：句柄一关，KILL_ON_JOB_CLOSE 立刻发动
_job_object_handle = None

#: JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE / JobObjectExtendedLimitInformation
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS = 9


def _live2d_guard_path() -> Path:
    """崩溃打点落在 logs/ 下（运行期诊断文件，不进 data/ 的业务数据区）。"""
    return _resolve_root() / "logs" / _LIVE2D_GUARD_NAME


def _read_live2d_guard() -> dict:
    """读崩溃打点；坏文件一律当没有（守卫坏掉不能反过来阻止启动）。"""
    try:
        path = _live2d_guard_path()
        if not path.is_file():
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError) as e:
        log.debug("读取 live2d 崩溃守卫失败: %s", e)
        return {}


def _write_live2d_guard(stage: str, attempts: int) -> None:
    """写崩溃打点（带 fsync：进程下一步可能就没了）。"""
    try:
        path = _live2d_guard_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"stage": stage, "attempts": int(attempts), "ts": time.time()}
        with path.open("w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
            f.flush()
            try:
                os.fsync(f.fileno())
            except (OSError, ValueError):
                pass
    except (OSError, ValueError) as e:
        log.debug("写 live2d 崩溃守卫失败: %s", e)


def _clear_live2d_guard() -> None:
    """清掉打点（live2d 跑通 / 已回落到 sprite 时调用）。"""
    try:
        path = _live2d_guard_path()
        if path.is_file():
            path.unlink()
    except (OSError, ValueError) as e:
        log.debug("清除 live2d 崩溃守卫失败: %s", e)


def _rotate_live_crash_log() -> None:
    """运行期轮转：crash.log 涨过上限就把 faulthandler 重绑到新文件。

    faulthandler 绑的是 fd，轮转必须先 disable 再关旧句柄，否则下次崩溃会往已
    关闭的 fd 上写（直接再崩一次）。
    """
    global _crash_log_fh
    try:
        crash_path = _resolve_root() / "crash.log"
        if not crash_path.is_file() or crash_path.stat().st_size <= _CRASH_LOG_MAX_BYTES:
            return
        import faulthandler
        faulthandler.disable()
        if _crash_log_fh is not None:
            try:
                _crash_log_fh.close()
            except (OSError, ValueError):
                pass
        rotated = _rotate_crash_log(crash_path)
        _crash_log_fh = crash_path.open("a", encoding="utf-8")
        if rotated:
            _crash_log_fh.write("[rotated] crash.log 超过上限，上一份见 crash.log.1\n")
            _crash_log_fh.flush()
        faulthandler.enable(_crash_log_fh)
    except (OSError, ValueError, KeyError, TypeError) as e:
        log.debug("运行期 crash.log 轮转失败: %s", e)


def _crash_mark(stage: str) -> None:
    """崩溃打点：动 WebEngine 之前先落盘（原生崩溃会带走进程，缓冲等于没写）。

    写进 crash.log 并 fsync —— 崩溃栈紧跟在它后面，一眼看出死在哪一步；
    写进守卫文件 —— 下次启动据此判断「上次是不是死在创建 live2d 上」。
    """
    _rotate_live_crash_log()
    line = "[crash-mark] 正在创建 live2d: " + str(stage)
    try:
        if _crash_log_fh is not None:
            _crash_log_fh.write(line + "\n")
            _crash_log_fh.flush()
            try:
                os.fsync(_crash_log_fh.fileno())
            except (OSError, ValueError):
                pass
        else:
            with (_resolve_root() / "crash.log").open("a", encoding="utf-8") as f:
                f.write(line + "\n")
                f.flush()
    except (OSError, ValueError) as e:
        log.debug("crash.log 打点失败: %s", e)
    prev = _read_live2d_guard()
    attempts = int(prev.get("attempts", 0) or 0) if prev else 0
    _write_live2d_guard(stage, attempts)


def _prepare_live2d_crash_fallback() -> dict:
    """启动早期：上一次死在创建 live2d 上的话，本轮降级（必须赶在 QApplication 之前）。

    策略：
    * 第 1 次发现 → 给 Chromium 加软渲染 flag 再试一次（GPU 驱动 / ANGLE 是这类
      access violation 的常见源头，软件 GL 路径能把它们绕开）；
    * 第 2 次仍然崩 → 本轮直接 sprite 渲染器，先把桌面还给用户，并清掉守卫让下
      一轮再带软渲染重试（不会永久锁死在 sprite）。
    """
    global _FORCE_SPRITE_RENDERER
    state = _read_live2d_guard()
    stage = str(state.get("stage", "") or "")
    if not stage.startswith("live2d"):
        return {"crashed": False}
    attempts = int(state.get("attempts", 0) or 0) + 1
    if attempts >= _LIVE2D_FORCE_SPRITE_ATTEMPTS:
        _FORCE_SPRITE_RENDERER = True
        _clear_live2d_guard()
        log.warning("上次启动连续 %d 次崩在 Live2D 创建上（%s）：本轮强制 sprite 渲染",
                    attempts, stage)
        return {"crashed": True, "attempts": attempts, "force_sprite": True}
    flags = os.environ.get("QTWEBENGINE_CHROMIUM_FLAGS", "")
    if "--disable-gpu" not in flags:
        os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] = (
            flags + " " + _SOFTWARE_RENDER_FLAGS).strip()
    _write_live2d_guard(stage, attempts)
    log.warning("上次启动崩在 Live2D 创建上（%s）：本轮启用 Chromium 软渲染兜底", stage)
    return {"crashed": True, "attempts": attempts, "force_sprite": False}


def _install_kill_on_close_job() -> bool:
    """把本进程放进带 JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE 的 Job Object（Windows）。

    背景（审核 Q14）：MCP server 是 Popen 出来的独立 python 进程，父进程被系统
    杀掉（原生崩溃 / 任务管理器结束任务）时它们不会跟着死，会变成孤儿继续啃
    CPU/GPU/内存。app/mcp/ 不许改，所以绑定只能在入口侧补：整个进程树挂进一个
    Job，进程一死内核按 KILL_ON_JOB_CLOSE 连根收掉。

    子进程必须在本函数之后创建才会进 Job（没有 CREATE_BREAKAWAY_FROM_JOB 的
    Popen 默认加入父进程的 Job），所以调用点必须在 main() 最前面。
    """
    global _job_object_handle
    if sys.platform != "win32":
        return False
    if _job_object_handle is not None:
        return True
    try:
        import ctypes
        from ctypes import wintypes
    except Exception as e:  # noqa: BLE001
        log.debug("ctypes 不可用，跳过 Job Object: %s", e)
        return False

    class _IO_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_ulonglong),
            ("WriteOperationCount", ctypes.c_ulonglong),
            ("OtherOperationCount", ctypes.c_ulonglong),
            ("ReadTransferCount", ctypes.c_ulonglong),
            ("WriteTransferCount", ctypes.c_ulonglong),
            ("OtherTransferCount", ctypes.c_ulonglong),
        ]

    class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
            ("IoInfo", _IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
    kernel32.SetInformationJobObject.argtypes = (
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
    kernel32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)

    handle = kernel32.CreateJobObjectW(None, None)
    if not handle:
        log.debug("CreateJobObjectW 失败: WinError %s", ctypes.get_last_error())
        return False
    info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
    info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not kernel32.SetInformationJobObject(
            handle, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS,
            ctypes.byref(info), ctypes.sizeof(info)):
        log.debug("SetInformationJobObject 失败: WinError %s", ctypes.get_last_error())
        kernel32.CloseHandle(handle)
        return False
    if not kernel32.AssignProcessToJobObject(handle, kernel32.GetCurrentProcess()):
        err = ctypes.get_last_error()
        kernel32.CloseHandle(handle)
        log.warning("Job Object 绑定失败（WinError %s）：MCP 子进程只能靠退出钩子收尾", err)
        return False
    _job_object_handle = handle
    log.info("进程树已绑定 KILL_ON_JOB_CLOSE Job Object：父进程消失时子进程一起收掉")
    return True


#  全局异常处理


def _crash_handler(exc_type, exc, tb) -> None:
    """全局异常处理器：崩溃时打印错误到控制台 + 写入 crash.log（已脱敏）。"""
    import traceback
    import sys as _sys
    msg = "".join(traceback.format_exception(exc_type, exc, tb))
    _sys.stderr.write(msg)
    try:
        crash_path = _resolve_root() / "crash.log"
        _rotate_live_crash_log()
        with crash_path.open("a", encoding="utf-8") as f:
            f.write("\n" + "=" * 60 + "\n")
            f.write(_sanitize_crash_text(msg))
        print(f"  [CRASH] 崩溃日志已写入: {crash_path}", file=_sys.stderr)
    except (OSError, ValueError, KeyError, TypeError) as e:
        log.debug("ignored: %s", e)


#  入口

# faulthandler 的输出文件句柄（模块级引用，防 GC 关闭文件）
_crash_log_fh = None


def _enable_crash_diagnostics() -> None:
    """记录原生崩溃与子线程异常到 crash.log。

    写入前先做卫生：上一轮内容就地脱敏 → 超 256KB 轮转成 crash.log.1 → 再 append
    本轮。faulthandler 要稳定 fd，因此不能用 RotatingFileHandler；运行期轮转由
    _rotate_live_crash_log() 负责（先 disable 再换 fd）。
    """
    global _crash_log_fh
    import faulthandler
    import threading
    import traceback
    try:
        crash_path = _resolve_root() / "crash.log"
        _sanitize_crash_log_inplace(crash_path)
        if _rotate_crash_log(crash_path):
            log.info("crash.log 超过 %d KB，已轮转为 crash.log.1",
                     _CRASH_LOG_MAX_BYTES // 1024)
        _crash_log_fh = crash_path.open("a", encoding="utf-8")
        _crash_log_fh.write("\n" + "=" * 60 + "\n[session start]\n")
        _crash_log_fh.flush()
        faulthandler.enable(_crash_log_fh)

        def _thread_hook(args):
            msg = _sanitize_crash_text("".join(traceback.format_exception(
                args.exc_type, args.exc_value, args.exc_traceback)))
            if _crash_log_fh is None:
                return
            try:
                _crash_log_fh.write(f"\n[THREAD {args.thread.name}] {msg}")
                _crash_log_fh.flush()
            except (OSError, ValueError, KeyError, TypeError) as e:
                log.debug("ignored: %s", e)
            logging.getLogger(__name__).error(
                "子线程异常 [%s]: %s", args.thread.name, msg)
        threading.excepthook = _thread_hook
    except (OSError, ValueError, KeyError, TypeError) as e:
        log.debug("ignored: %s", e)


def _reclaim_orphan_runs_early() -> None:
    """启动时回收上一个进程遗留的 running run（失败不影响启动）。"""
    try:
        from .brain.trace import TraceRecorder
        t = TraceRecorder(Path(__file__).resolve().parent.parent / "data" / "traces.db")
        n = t.reclaim_orphan_runs()
        if n:
            log.info("启动回收：%d 条遗留的 running run 标成 failed（上一次进程没正常收尾）", n)
    except Exception:  # noqa: BLE001
        log.warning("启动回收遗留 running run 失败（不影响启动）", exc_info=True)


def main() -> int:
    from .core.single_instance import SingleInstance
    instance = SingleInstance(_resolve_root())
    if not instance.acquire():
        if instance.notify():
            return 0
        print("桌宠已在运行，但唤醒失败，请稍后重试。", file=sys.stderr)
        return 1
    try:
        return _run_main(instance)
    finally:
        instance.close()


def _run_main(instance) -> int:
    import sys as _sys
    _sys.excepthook = _crash_handler
    _enable_crash_diagnostics()
    # Job Object 必须排在所有子进程（MCP / TTS / 子 agent）之前，
    # 否则那批进程不在 job 里，父进程一死照样变孤儿。
    _install_kill_on_close_job()
    # 上一次如果死在创建 live2d 上：本轮先上软渲染，连续两次就退回 sprite。
    # 必须在 QApplication 之前（Chromium flag 只在 QApplication 创建前生效）。
    _prepare_live2d_crash_fallback()
    # 渲染器把「正在创建 live2d」落进 crash.log；live2d 真跑通了清掉崩溃守卫
    from .animation.renderer_factory import set_crash_hooks
    set_crash_hooks(mark=_crash_mark, live2d_ok=_clear_live2d_guard)
    # 启动就把上一个进程留下的 running 行判死 —— 不能等「打开聊天窗」才做：
    # 用户可能只看控制台不开窗，那样控制台会一直挂着一堆假的「进行中」。
    _reclaim_orphan_runs_early()
    try:
        return _main_inner(instance)
    except Exception:
        _sys.excepthook(*_sys.exc_info())
        return 1


def _main_inner(instance=None) -> int:
    args = _parse_args()

    # 配置日志级别
    import logging as _logging
    from logging.handlers import RotatingFileHandler
    fmt = _logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    _logging.basicConfig(
        level=_logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    # 文件日志（轮转 2MB×3）：比控制台重定向可靠，也方便回看
    try:
        log_dir = _resolve_root() / "logs"
        log_dir.mkdir(exist_ok=True)
        fh = RotatingFileHandler(log_dir / "pet.log", maxBytes=2_000_000,
                                 backupCount=3, encoding="utf-8")
        fh.setFormatter(fmt)
        fh.setLevel(_logging.INFO)
        _logging.getLogger().addHandler(fh)
    except (OSError, ValueError, KeyError, TypeError) as e:
        log.debug("ignored: %s", e)
    # 降噪：第三方库的常规噪音不进控制台/文件（保留 WARNING+）
    for noisy in ("urllib3", "httpx", "httpcore", "asyncio", "websockets"):
        _logging.getLogger(noisy).setLevel(_logging.WARNING)
    cfg_path = (_resolve_root() / args.config) if not Path(args.config).is_absolute() else Path(args.config)
    log_level = "INFO"
    if cfg_path.is_file():
        try:
            import yaml
            with cfg_path.open("r", encoding="utf-8") as f:
                d = yaml.safe_load(f) or {}
            log_level = (d.get("app", {}) or {}).get("log_level", "INFO")
            _logging.getLogger().setLevel(getattr(_logging, log_level.upper(), _logging.INFO))
        except Exception as e:  # noqa: BLE001
            # 只是想提前读个日志级别，属于尽力而为：yaml 语法错误
            # （ParserError 不在 ValueError 分支里）不能让程序在这里崩掉。
            # 真正的配置校验在 AppContext，那里会给出可操作的提示。
            log.debug("ignored: %s", e)

    # 启动横幅
    banner = _Banner(enabled=not args.no_banner)
    # 先读 config 拿角色名（横幅要用）
    _ensure_config(_resolve_root())
    char_name = "小汐"
    try:
        cfg = load_config(cfg_path)
        char_name = cfg.character.name or char_name
    except Exception as e:  # noqa: BLE001
        # 这里只是为了横幅拿个角色名，属于「尽力而为」：任何配置问题都不该在这里
        # 崩掉（yaml.ParserError / pydantic.ValidationError 都不在原捕获列表里）。
        # 真正的加载在 AppContext 里做，那里会给出可操作的错误提示。
        log.debug("ignored: %s", e)
    banner.title(char_name)

    # 启用桌面 OpenGL：Live2D（WebGL/Canvas）经 PyQtWebEngine 走 Chromium 时，
    # 默认 Qt 用 software rasterizer；显式选 AA_UseDesktopOpenGL 让 Chromium 跑真正的 GPU 路径。
    try:
        from PyQt5.QtCore import Qt as _Qt2
        _QCA.setAttribute(_Qt2.AA_UseDesktopOpenGL, True)
    except Exception:  # noqa: BLE001
        pass

    app = QApplication.instance() or QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName("desktop-pet")
    _icon_path = _resolve_root() / "assets" / "icon.ico"
    if _icon_path.is_file():
        app.setWindowIcon(QIcon(str(_icon_path)))
    else:
        _png_path = _resolve_root() / "assets" / "icon.png"
        if _png_path.is_file():
            app.setWindowIcon(QIcon(str(_png_path)))

    core = App(args, banner)
    # 把 App 实例挂到 QApplication，方便 UIController 调 Dashboard
    app._desktop_pet_app = core
    core.pet.show()

    if core.cfg.app.open_chat_on_start:
        from .ui.chat_window import ChatWindow
        from .brain.trace import TraceRecorder
        from .brain.langchain_config import LangChainAgentConfig
        trace = TraceRecorder(core.root / "data" / "traces.db")
        # 上一个进程（被杀 / 崩溃 / 直接关电）可能留下 status=running 的行：
        # 启动时判死，否则控制台上会永远挂着「进行中」。正在跑的那条不受影响
        # （回收只看属主进程还在不在 / 是不是本 recorder 未收尾的 run）。
        try:
            trace.reclaim_orphan_runs()
        except Exception:  # noqa: BLE001
            log.warning("启动回收遗留 running run 失败（不影响聊天）", exc_info=True)
        cw = ChatWindow(
            core.cfg.llm, core.cfg.character, core.cfg.sprite.directory,
            asr_enabled=core.cfg.asr.enabled,
            asr_model=core.cfg.asr.model_size,
            asr_language=core.cfg.asr.language,
            registry=core.tool_registry,
            context_provider=core._chat_context,
            trace_recorder=trace,
            backend=core.cfg.brain.backend,
            langchain_cfg=LangChainAgentConfig(
                enable_checkpointer=core.cfg.brain.langchain.enable_checkpointer,
                checkpoint_db=str(core.root / core.cfg.brain.langchain.checkpoint_db),
                max_iterations=core.cfg.brain.langchain.max_iterations,
                return_intermediate_steps=core.cfg.brain.langchain.return_intermediate_steps,
            ),
            # 长期记忆只有 sidecar 一份：standard 后端拿到的是同一个客户端
            memory_store=core.brain.memory_client,
            chat_cfg=core.cfg.chat,
            # 桌宠状态拉取器 —— 每次 chat_window._kickoff_llm 创建新
            # LangChainAgent 时拿当前 PetState 注入. 不传这个 callback 的话,
            # 新 agent._companion_state 永远是 None, 工具调
            # _get_companion_decision 返 None, middleware bypass 查表走
            # "弹窗确认" fallback (主人实测 10-17 10:46: 设 state=0/0/0/0
            # 后 lock_screen 还是被弹窗确认后调通).
            state_provider=lambda: core.state,
        )
        cw.reply_ready.connect(core._on_chat_reply_ready)
        cw.show()
        core.ui._chat_window = cw

    if instance is not None:
        def activate_existing():
            if instance.activation.is_set():
                instance.activation.clear()
                core.pet.show()
                core.ui._show_chat_window()
        activation_timer = QTimer(app)
        activation_timer.timeout.connect(activate_existing)
        activation_timer.start(200)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
