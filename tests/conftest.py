"""pytest 配置：依赖与数据隔离、真实模型开关、平台守卫和 Qt 单例。"""
import os
import sys
import tempfile
from pathlib import Path

import pytest

# 部分旧测试在收集阶段就创建 QApplication；必须在它们导入前选好后端，
# 不能等 qapp fixture 才设置。原生布局验证使用显式指定 windows 的独立进程。
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
# 将项目根目录添加到 sys.path，使 `from app.xxx import ...` 可用
sys.path.insert(0, str(ROOT))
from app.core.dependencies import enable_legacy_packages

enable_legacy_packages(ROOT)

# ⚠️ Windows DLL 顺序（记忆 sidecar 用的是 chromadb 的原生扩展）：
#    PyQt5 自带一份**旧版** MSVC 运行时（PyQt5/Qt5/bin/msvcp140.dll 等），
#    并把那个目录加进 DLL 搜索路径 —— 之后加载的原生扩展会捡到那份旧运行时，
#    chromadb 的 Rust 绑定就是这么炸的（access violation，整进程崩）。
#    趁 Qt 还没加载（下面的 ASR fixture 会 import PyQt5），先把**系统**那份
#    MSVC 运行时预加载进来，全进程就都用系统那份 → 不再抢。
from app.core.platform.msvc_runtime import preload_system_msvc_runtime  # noqa: E402

preload_system_msvc_runtime()

# ---------------------------------------------------------------------------
# token 台账路径覆盖
#
# 生产代码路径（llm_client / langchain_agent）会把每次请求的 usage 写进
# data/token-usage.jsonl —— **基线测量文件**，测试流量
# 写进去会把缓存命中率算废。所以整个测试会话把台账指到临时文件。
# ---------------------------------------------------------------------------
_TOKEN_LEDGER_ENV = "DESKTOP_PET_TOKEN_LEDGER"
_TOKEN_LEDGER = Path(tempfile.gettempdir()) / (
    f"desktop-pet-token-usage-test-{os.getpid()}.jsonl")
os.environ.setdefault(_TOKEN_LEDGER_ENV, str(_TOKEN_LEDGER))
try:
    _TOKEN_LEDGER.unlink()        # 每次测试会话从空台账开始
except OSError:
    pass

IS_WINDOWS = sys.platform == "win32"

# 直接依赖 Windows 专有 API / Windows 侧资产的测试模块
_WINDOWS_ONLY_MODULES = {
    "voice/test_asr.py",              # 语音识别依赖 sounddevice / winrt
    "voice/test_wake_word.py",        # 唤醒词依赖 sounddevice
    "tools/test_dangerous_tools.py",  # set_wifi / 锁屏 / 音量（PowerShell + pycaw）
    "tools/test_new_tools.py",        # 剪贴板 / 亮度 / 电量（pywin32 + WMI）
    "ui/test_confirm_dialog.py",   # 危险工具确认弹窗覆盖锁屏 / Wi-Fi
}

# 非 Windows 平台上直接不收集这些模块（collect_ignore 是 pytest 认识的变量名）
collect_ignore = [] if IS_WINDOWS else sorted(_WINDOWS_ONLY_MODULES)


def pytest_configure(config):
    """注册自定义 marker，避免 pytest 输出 "PytestUnknownMarkWarning"。"""
    config.addinivalue_line("markers", "real_model: invokes a real model or live model service")
    if config.getoption("--run-real-models"):
        os.environ["DESKTOP_PET_REAL_MODELS"] = "1"
        for key in ("DESKTOP_PET_COVER_E2E", "DESKTOP_PET_MEMORY_SIDECAR_REAL", "DESKTOP_PET_MEMORY_SIDECAR_E2E"):
            os.environ[key] = "1"
    config.addinivalue_line(
        "markers",
        "slow: 性能 / 多线程边界测试，受 coverage/sys.settrace 计时放大，"
        "CI 默认跳、nightly / 本地手动 `--run-slow` 才跑。",
    )


def pytest_addoption(parser):
    """注册耗时测试与真实模型测试的显式开关。"""
    parser.addoption("--run-real-models", action="store_true", help="启用真实模型与联网端到端用例")
    parser.addoption(
        "--run-slow",
        action="store_true",
        default=False,
        help="也跑 @pytest.mark.slow 用例（默认跳过，受 coverage 计时放大）。",
    )


def pytest_collection_modifyitems(config, items):
    """默认 deselect 所有 slow tests，除非 --run-slow 被显式打开。"""
    if not config.getoption("--run-real-models"):
        for item in items:
            if "real_model" in item.keywords or item.path.name in {
                "test_real_langchain_e2e.py", "test_memory_sidecar_real_models.py", "test_memory_sidecar_e2e.py"
            }:
                item.add_marker(pytest.mark.skip(reason="真实模型默认关闭，使用 --run-real-models 开启"))
    if config.getoption("--run-slow"):
        return
    skip_slow = pytest.mark.skip(reason="slow（默认跳过，加 --run-slow 才跑）")
    for item in items:
        if "slow" in item.keywords:
            item.add_marker(skip_slow)


@pytest.fixture(scope="session", autouse=True)
def _mock_asr_model_load():
    """把 ASR **模型加载** mock 掉（整个测试会话），但**不关掉**预热代码路径。

    ChatWindow 构造完会延迟 1s 预热 faster-whisper。真正的模型加载
    （ctranslate2 / OpenMP 初始化）在 Windows 上会直接崩进程
    （Windows fatal exception: access violation，pytest exit 139），
    所以测试里必须挡住**模型加载**这一步。

    P0-10 修完之后，预热跑在后台线程、GUI 线程不再碰原生库；这里仍然把
    _get_model 换成秒回的假货，保证测试永远不加载真模型 —— 但预热路径本身
    （排程 / 后台线程 / 完成信号 / 幂等 / 析构保护）保持**真实**，
    由 tests/voice/test_asr_warmup_thread.py 专门覆盖。
    """
    try:
        from app.modules.voice import asr as asr_mod
    except Exception:  # noqa: BLE001
        yield
        return

    sentinel = object()

    def _fake_get_model(self, *args, **kwargs):  # noqa: ANN001, ARG001
        return sentinel

    original = asr_mod.SpeechRecognizer._get_model
    asr_mod.SpeechRecognizer._get_model = _fake_get_model
    yield
    asr_mod.SpeechRecognizer._get_model = original


@pytest.fixture(scope="session", autouse=True)
def _isolate_repo_data_dir(tmp_path_factory):
    """测试会话期间，**仓库 data/ 一个字节都不许被写**。

    应用里有两处「相对路径」默认值（相对进程 CWD = 仓库根）：
      · app/modules/chat/chat_store.py —— ChatStore 默认 data/chat_history.db：
        建一个 ChatWindow 就会把**测试消息追加进用户的真实聊天历史**；
      · app/agents/memory/_companion_log.py —— _default_log_path() → data/companion_log.txt：
        写一条决策 trace 就往用户的真实日志里追加一行。

    数据红线：测试不许碰用户数据。（记忆那边同样有一条闸：
    整套用例**不许**拉起真的 sidecar 子进程，见
    tests/memory/test_memory_tools_sidecar.py::test_brain_never_spawns_a_sidecar_inside_the_test_suite。）
    """
    tmp = tmp_path_factory.mktemp("repo_data_isolation")

    # 决策 trace 日志 → 临时文件
    from app.agents.memory import _companion_log as cl_mod
    _orig_log_path = cl_mod._default_log_path
    log_path = tmp / "companion_log.txt"
    cl_mod._default_log_path = lambda: log_path

    # 聊天历史 → 临时 db（ChatWindow 建的 ChatStore 没显式传路径）
    from app.modules.chat import chat_store as cs_mod
    _orig_init = cs_mod.ChatStore.__init__
    chat_db = tmp / "chat_history.db"
    legacy_json = tmp / "chat_history.json"

    def _patched_init(self, data_file=None, *args, **kwargs):
        if data_file is None:
            data_file = chat_db
        kwargs.setdefault("legacy_json", legacy_json)
        _orig_init(self, data_file, *args, **kwargs)

    cs_mod.ChatStore.__init__ = _patched_init
    # StateManager 的 root 不会传给 SaveStore；未指定 path 时它会按 CWD
    # 读取真实存档，拍一拍测试随后会把测试时间戳写回用户的 pet_state.json。
    from app.core.persistence import save as save_mod
    from app.ui.chat_window import ChatWindow
    from app.agents.tools import _multimodal

    original_save_init = save_mod.SaveStore.__init__
    original_uploads = ChatWindow._uploads_dir
    original_generated_uploads = _multimodal._uploads_dir
    repo_root = Path(__file__).resolve().parents[1]

    def isolated_save_init(self, path=None, *args, **kwargs):
        if path is None and Path.cwd().resolve() == repo_root:
            path = tmp / "pet_state.json"
        original_save_init(self, path, *args, **kwargs)

    def uploads_dir(*_args):
        folder = tmp / "assets" / "uploads"
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    save_mod.SaveStore.__init__ = isolated_save_init
    ChatWindow._uploads_dir = uploads_dir
    _multimodal._uploads_dir = uploads_dir
    try:
        yield
    finally:
        _multimodal._uploads_dir = original_generated_uploads
        ChatWindow._uploads_dir = original_uploads
        save_mod.SaveStore.__init__ = original_save_init
        cs_mod.ChatStore.__init__ = _orig_init
        cl_mod._default_log_path = _orig_log_path


@pytest.fixture(scope="session", autouse=True)
def _isolate_voice_service_settings(tmp_path_factory):
    """默认语音开关取自测试目录；显式传入的配置根目录仍照常生效。

    用户在控制台关闭语音，不应让音源解析/队列测试变成真实配置相关的失败。
    模型加载与外部服务仍由各测试自己的替身及真实模型标记控制。
    """
    from app.modules.voice import service
    root = tmp_path_factory.mktemp("voice_service_settings")
    original = service.app_root
    service.app_root = lambda: root
    try:
        yield
    finally:
        service.app_root = original


@pytest.fixture(scope="session", autouse=True)
def _cleanup_test_token_ledger():
    """测试会话结束后删掉临时台账文件（仓库 data/ 一个字节都不碰）。"""
    yield
    try:
        _TOKEN_LEDGER.unlink()
    except OSError:
        pass


# 真的 schtasks 入口（被下面的 fixture 暂时换掉时用）
_REAL_SCHTASKS_RUN = None


@pytest.fixture(scope="session", autouse=True)
def _no_system_alarm_shell():
    """测试期间**不许碰 Windows 计划任务**。

    win_alarm 会真的调 schtasks 注册 / 删除 desktop-pet-alarm-* 任务：
      · cleanup_stale() 扫到就删 —— 跑一遍测试可能把主人**真的**设好的
        闹钟删掉（「关掉也会响」就成了假话）；
      · 它跑在后台线程里，subprocess 调用会漏到别的用例的断言上
        （test_open_tools_pytest 的「没用 Popen」就是这么被打破的）；
      · schtasks /query 最长 25 秒，测试慢得没道理。
    真要验真计划任务的用例用 real_schtasks fixture 临时换回来。
    """
    global _REAL_SCHTASKS_RUN
    from app.core.platform import win_alarm

    _REAL_SCHTASKS_RUN = win_alarm._run
    win_alarm._run = lambda *args, **kwargs: (1, "")
    yield
    win_alarm._run = _REAL_SCHTASKS_RUN


@pytest.fixture
def real_schtasks(_no_system_alarm_shell):
    """临时把 win_alarm 的 _run 换回真的（真系统计划任务用例专用）。"""
    from app.core.platform import win_alarm

    noop = win_alarm._run
    win_alarm._run = _REAL_SCHTASKS_RUN
    try:
        yield
    finally:
        win_alarm._run = noop


@pytest.fixture
def allow_loopback_fetch(monkeypatch):
    """让公网抓取在测试里可以连本机临时起的 HTTP 服务器。

    公网抓取默认拒绝解析到环回 / 私有地址的域名（SSRF 防护，
    见 app/core/network/public_http.py）。测试要抓的正是本机测试服务器，
    所以这里把解析器放宽到环回地址，其余地址照旧按公网规则拒。
    """
    from app.core.network import public_http

    def _resolve(url):
        host = url.host or ""
        if host in ("127.0.0.1", "::1", "localhost"):
            return host
        return public_http.resolve_public_address(url)

    def _stream(*args, **kwargs):
        kwargs["resolve"] = _resolve
        return public_http.public_stream(*args, **kwargs)

    monkeypatch.setattr("scripts.rvc.audio_source.public_stream", _stream)


@pytest.fixture(scope="session")
def qapp():
    """提供 QApplication 单例（Qt 测试需要）。"""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from app.core.qt.qt_compat import QApplication
    # 只传程序名，不把 pytest 自己的 argv 喂给 Qt，避免 --cov-report 等参数被 Qt 误解析
    app = QApplication.instance() or QApplication(sys.argv[:1])
    yield app
    # 不退出 app，让 pytest 收尾


def pytest_report_header(config):
    if not IS_WINDOWS:
        return (f"[platform] {sys.platform}：已跳过 {len(_WINDOWS_ONLY_MODULES)} "
                f"个 Windows-only 测试模块")
