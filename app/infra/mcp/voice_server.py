r"""语音 MCP server：桌宠**自己决定**要不要发语音 / 唱歌。

工具
----
  speak   念一段话（可选情绪）      -> 本地工具名 mcp_voice_speak
  sing    按旋律唱一段歌词 **或翻唱指定的某首歌** -> 本地工具名 mcp_voice_sing
  status  报服务在不在、有哪些音色可用 -> 本地工具名 mcp_voice_status

四条铁律（主人定的）
--------------------
**使用已配置的云端语音或本机模型**（GPT-SoVITS 服务 + RVC 权重），
   **绝不下载任何模型权重**；云端克隆只上传配置的参考音频。
**诚实**：做了什么、产物在哪、哪一步失败，都要说清楚；
   没产出文件就**不许**说「已发送」。
**语音条前面不加方括号标签**（「[翻唱-清唱版]」那种标签主人嫌出戏），
   要说话就另外发一条普通文字消息。
**翻唱不许造假**（主人投诉：「叫桌宠唱某某歌曲她并不会搜索这个歌并且调用 rvc
   翻唱，导致直接念自己编的词」）——唱《XXX》必须去找**真的那首歌**，
   找不到就**如实说找不到**，绝不允许把自己编的词当成那首歌唱给主人。

两段式：先回复，音频后到（主人定的）
------------------------------------
主人原话：「桌宠唱歌合成语音前应该先回复的」。所以：

  · **工具立刻返回**（远小于一秒）：合成在**后台线程**里跑；
  · **绝不自动播放**：产物只落盘，**点语音条才放**（自动播会被主人当成打扰）；
  · 模型看到的结果文本必须写清楚「**现在还没好**」，
    让它先回一句「我去唱一下，等我一会儿」，**不许**说「唱完了」；
  · 合成好了 / 失败了，聊天窗自己会冒出来（看 .voicejob.json 任务文件），
    主人什么都不用做。

任务文件（生产端写、界面端读）
------------------------------
  · <任务号>.voicejob.json —— 状态 pending / done / failed，
    done 时带 path / duration / size，failed 时带 error；
  · <任务号>.wav —— 最终产物；旁边还有 <任务号>.wav.voice.json（界面画语音条用）。

参考实现：E:\study\qq-bridge-main\qq-bridge-main\src\mcp-local-media.js
（local_speak / local_sing / local_media_status）。那边是「发到 QQ 会话」，
这边是「在本机放给主人听 + 落盘」，其余契约（措辞规则、失败语义、
绝不下载）保持一致。
"""
from __future__ import annotations

from app.core.paths import app_root
import argparse
import json
import logging
import os
import random
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import uuid
import urllib.parse
import urllib.request
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Optional

from scripts.rvc.audio_source import http_url, probe_audio

log = logging.getLogger(__name__)

#: 项目根（app/infra/mcp/voice_server.py → 上两级）
PROJECT_ROOT = app_root()

#: 情绪参考库：本地情绪名 ← 主人/模型可能说的各种叫法
#: 键是本地 voice/<voice_dir>/emotions/<名字>.wav 的文件名（不含扩展名）。
EMOTION_ALIASES: dict[str, str] = {
    "中性": "neutral", "平静": "neutral", "普通": "neutral", "neutral": "neutral",
    "愤怒": "anger", "生气": "anger", "恼火": "anger", "anger": "anger", "angry": "anger",
    "惊讶": "surprise", "吃惊": "surprise", "surprise": "surprise", "surprised": "surprise",
    "悲伤": "sad", "难过": "sad", "伤心": "sad", "sad": "sad",
    "紧张": "nervous", "不安": "nervous", "nervous": "nervous",
    "恐惧": "fear", "害怕": "fear", "fear": "fear",
    "轻声": "soft", "温柔": "soft", "soft": "soft",
    "耳语": "whisper", "低语": "whisper", "whisper": "whisper",
}

#: 情绪名 → 中文标签（给 status 看）
EMOTION_LABELS: dict[str, str] = {
    "neutral": "中性", "anger": "愤怒", "surprise": "惊讶", "sad": "悲伤",
    "nervous": "紧张", "fear": "恐惧", "soft": "轻声", "whisper": "耳语",
}


# ---------------------------------------------------------------------------
# MCP 工具定义
# ---------------------------------------------------------------------------

TOOLS = [
    {
        "name": "speak",
        "description": (
            "按声音页的配置把一句话念出来：云端使用小米/MiniMax/OpenAI 语音 API，"
            "本地使用已有 GPT-SoVITS，不下载任何模型权重。"
            "适合：一句很短的提醒、哼一声、撒娇的一句吐槽、念句台词。"
            "不适合：长篇解释——那种用文字回就行。"
            "规矩：①语音条**前面不要加方括号标签**（例如「[语音]」「[朗读]」），"
            "主人嫌那玩意儿像在读任务卡；要说话就另外发一条普通文字消息；"
            "②语音是打断，不是每轮都要用，大部分回合用文字就好；"
            "③失败就如实告诉主人哪一步失败，**不要假装已经发出**；"
            "④**两段式**：工具是**后台合成**的 —— 它**立刻**返回，音频过一会儿才做好。"
            "所以调完工具**马上**回主人一句（比如「念给你听啦~」），"
            "**不要说「念完了」**（那时还没念完）；"
            "合成好了聊天窗会自己冒出语音条，主人**点一下**才放（不会自动出声）。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string",
                         "description": "要念的话。中文一两句最好，太长会显得像念稿。"},
                "emotion": {"type": "string",
                            "description": "可选：情绪。可选值见 mcp_voice_status 的情绪参考列表"
                                           "（中性/愤怒/惊讶/悲伤/紧张/恐惧/轻声/耳语）。"
                                           "不填就用默认音色。"},
                "speed": {"type": "number",
                          "description": "可选：语速 0.5~2.0，默认 1.0。"},
            },
            "required": ["text"],
        },
    },
    {
        "name": "sing",
        "description": (
            "用本机 RVC 唱歌。两种模式（song 和 lyrics **二选一**）：\n"
            "① **翻唱**（主人说「唱《XXX》」「翻唱某某歌」「来一首某某」）：传 song（歌名，可选 artist）。"
            "直接传歌名和歌手，后台会搜索并校验公开音源，无需先调用 web_search 找直链。"
            "已知音频链接或播放页可以带 url；不要猜测或拼接下载地址。"
            "找不到时如实说明，不要重复搜索相同失效链接。"
            "本机负责下载 → 分离人声 → 用「大肥鱼」的音色做音转音 → "
            "把原伴奏混回去（mix 决定混不混）→ 放给主人听。\n"
            "② **按旋律唱一段词**（主人说「唱一句」「唱段歌词」「哼一段」）：传 lyrics。"
            "和 mcp_voice_speak 的区别：speak 是平读（念白），sing 会给每个字配一个音高、"
            "并把音高在字内保持住，所以听起来是在唱而不是在念。"
            "旋律是**按这段词现编的调**，不是原创歌曲——要这么跟主人说明，别自称原创；"
            "歌词直接给文本就行，不要写曲谱或音符。\n"
            "**主人点了具体歌名就一定走 ①**：把歌名当 lyrics 唱出来 = 自己编词冒充那首歌，"
            "主人最烦这个（他原话：「叫桌宠唱某某歌曲她并不会搜索这个歌并且调用 rvc 翻唱，"
            "导致直接念自己编的词」）。\n"
            "规矩：①翻唱必须是**真的那首歌** —— 找不到就如实说「没找到这首歌」，"
            "**绝不许**把自己编的词当成那首歌唱，宁可说不唱；"
            "②翻唱出来的是**翻唱**（大肥鱼的嗓子唱原曲、伴奏是原曲的），不是原唱，要这么说明；"
            "伴奏被静音（清唱版）时也要说明；"
            "③找歌 / 下载 / 人声分离 / 音转音哪一步失败，就说**是哪一步**失败，不要含糊；"
            "④语音条前面**不要加方括号标签**，要说话就另外发一条普通文字消息；"
            "⑤语音是打断，不是每轮都要用，大部分回合用文字就好；"
            "⑥失败就如实说失败（哪一步没成），**不要假装唱过了**；"
            "⑥.5 失败信息里的**路径、数字、超时秒数原样抄给主人**（比如 "
            "E:\\AI\\RVC 开头的那种路径），"
            "别凭记忆改写路径 —— 抄错路径主人没法自己查；"
            "⑦**两段式**：工具是**后台合成**的 —— 它**立刻**返回（不会卡住你几十分钟），"
            "音频要过一会儿才做好。所以调完工具**马上**回主人一句**你自己的话**，"
            "**每次换一种说法**：下面只是长度参考，**别把 hint 原样复述**"
            "（「这就去翻」/「我去唱一下，等我一会儿~」/「要下载再分离人声，"
            "跑几分钟，好了直接发你」—— 同一句话连着用会像复读机）；"
            "**不要说「唱完了」**（那时还没唱完）；"
            "合成好了聊天窗会自己冒出语音条，主人**点一下**才放（不会自动出声）；"
            "没合成出来也会如实说失败。\n"
            "耗时（**照实说，别报少**）：本机 RVC 走 CPU（显卡被 TTS 占着），"
            "**整首歌大约 15-20 分钟**（分离 5 分钟左右 + 音转音十几分钟），"
            "只唱副歌/一小段只要 2-3 分钟 —— 主人催的话可以主动提议「要不要只唱副歌」；"
            "想快点就用 start/end 只唱一段（比如副歌）。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "song": {"type": "string",
                         "description": "要翻唱的歌名（例：「月亮代表我的心」）。"
                                        "给了就走翻唱流程：找歌 → 下载 → 分离人声 → RVC 音转音 → 播放。"},
                "artist": {"type": "string",
                           "description": "可选：歌手名（例：「邓丽君」）。同名歌多的时候用它消歧。"},
                "url": {"type": "string",
                        "description": "可选：已知的公开音频链接或含音频的播放页（http/https）。"
                                       "后台验证内容；链接失效且提供 song 时自动换音源。"},
                "lyrics": {"type": "string",
                           "description": "按旋律唱的歌词。和 song 二选一："
                                          "主人没点具体某首歌、要的是「唱点什么」时才用它。"},
                "start": {"type": "number",
                          "description": "可选：只取歌曲的某一段（起始秒）。比如只唱副歌。"},
                "end": {"type": "number",
                        "description": "可选：片段结束秒（秒）。不填就到结尾。"},
                "mix": {"type": "string",
                        "description": "可选：原伴奏要不要混回去。"
                                       "auto=有伴奏就混（默认，完整翻唱）；on=必须带伴奏；"
                                       "off=只要人声（清唱版，伴奏被静音）。"},
                "mix_volume": {"type": "number",
                               "description": "可选：伴奏音量倍数，默认 0.75（压在人声下面）。"},
                "pitch": {"type": "integer",
                          "description": "可选：变调半音数，-12 ~ 12。0 表示不改调。"},
                "speed": {"type": "number",
                          "description": "可选：语速（只对 lyrics 模式生效），0.85 左右更像唱。"},
                "seed": {"type": "integer",
                         "description": "可选：随机种子（只对 lyrics 模式生效）。"
                                        "换个数就是另一条旋律；不给就每次随机。"},
                "base": {"type": "number",
                         "description": "可选：旋律基准音高 Hz（只对 lyrics 模式生效，默认 329.63）。"
                                        "调高整体更亮，调低更沉。"},
            },
        },
    },
    {
        "name": "status",
        "description": (
            "查看本机语音服务是否就绪：TTS 合成服务在线与否、有哪些音色/情绪参考在本机。"
            "只读探测，**不会下载任何模型**；本机没有的会写明「音色不在本地」。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {},
        },
    },
]


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------

def _ok(text: str) -> dict:
    """成功结果（MCP content 格式）。"""
    return {"content": [{"type": "text", "text": text}]}


def _fail(text: str) -> dict:
    """失败结果。前缀「失败：」是本项目的工具失败契约（见 app/agents/tools/_core.py）。"""
    return {"content": [{"type": "text", "text": "失败：" + text}], "isError": True}


def _cfg() -> dict:
    """读 companion_config.yaml 的 voice 段。"""
    try:
        from app.modules.voice.voice import load_voice_settings
        return load_voice_settings() or {}
    except Exception as e:  # noqa: BLE001
        log.warning("读 voice 配置失败：%s", e)
        return {}


def _abs(path_str: str, base: Optional[Path] = None) -> Path:
    """相对路径按项目根（可指定 base）解析成绝对路径。"""
    p = Path(str(path_str)).expanduser()
    if p.is_absolute():
        return p
    return ((base or PROJECT_ROOT) / p)


def _out_dir(cfg: dict) -> Path:
    """语音产物目录（不存在就建）。"""
    d = _abs(cfg.get("output_dir") or "data/voice_out")
    try:
        d.mkdir(parents=True, exist_ok=True)
    except OSError as e:  # noqa: BLE001
        log.warning("建语音产物目录失败 %s：%s", d, e)
    return d


def _stamp() -> str:
    """文件名用的时间戳。"""
    return time.strftime("%Y%m%d-%H%M%S")


def _wav_info(path: Path) -> tuple[int, float]:
    """(字节数, 秒数)。读不出时长就返回 0.0。"""
    try:
        size = path.stat().st_size
    except OSError:
        size = 0
    dur = 0.0
    try:
        import wave
        with wave.open(str(path), "rb") as w:
            rate = w.getframerate() or 1
            dur = w.getnframes() / float(rate)
    except Exception:  # noqa: BLE001
        dur = 0.0
    return size, dur


def _human_kb(size: int) -> str:
    return "%.1f KB" % (size / 1024.0)


# ---------------------------------------------------------------------------
# 跑子进程：超时 / **启动看门狗**都会把整棵进程树杀掉
# ---------------------------------------------------------------------------
#
# 为什么不能直接用 subprocess.run(timeout=…)：
#   它超时只 kill **直接子进程**。RVC / rvc_fetch 会再拉起自己的子进程
#   （ffmpeg、python 子模块），那些孙进程会活下来占着几个 GB 内存不放 ——
#   本机就出过「一个卡死的合成吃了 4.2 GB 内存，桌宠整个卡住」。
#   所以这里自己开进程组，超时时连孙进程一起杀。
#
# 为什么还要**启动看门狗**（墙钟超时管不了它）：
#   「语音假死」的真实形态不是慢，是**卡**：进程已经 create 出来了，却被
#   杀软/加载器拦在解释器跑起来之前 —— CPU 一直是 0、线程数 1、一个字节的
#   输出都没有。这种进程能一直活到墙钟超时（下载那条路是 1800 秒），主人那
#   边看到的就是「点了唱歌，桌宠没动静，也不说失败」。
#   所以：启动后 N 秒内**一点进展都没有**就当场判卡死、杀树、写终态。
#   判据是**三路活性**，任一成立就算活、并**永久撤掉**看门狗：
# 有输出（哪怕一个字节）
# 整棵子树累计 CPU 涨了
# 子树里冒出了**新进程 / 新线程**（有子进程在干活也算活）
#   为什么要第③路：RVC venv 的 python.exe 是**启动器**，它自己 CPU 恒为 0、
#   一个字节都不打印，真活干在它的子进程里；而下载/分离这两个阶段是**网络
#   I/O**，不出输出也不烧 CPU 本来就是正常的 —— 只看「输出 + CPU」会误杀
#   （用户实测：点《起风了》，10 秒就被判死）。
#   真在干活的进程（哪怕很慢：加载 torch、读 1.2GB 权重）总有一路在动，
#   **慢 ≠ 卡**，不许误杀。

#: 墙钟超时（进程跑出过东西，只是太慢）。
PROC_TIMEOUT = -1
#: 启动看门狗：启动后 N 秒毫无进展 → 判卡死。
PROC_STARTUP_STUCK = -2

#: 看门狗轮询间隔（秒）：每轮看一眼输出长了没、CPU 涨了没。
_PROC_POLL_S = 0.2

#: CPU 累计涨多少才算「有进展」（秒）。真卡死的进程是 0；解释器正常启动
#: 光 import 也要几十毫秒，0.01 秒两边分得开。
_PROC_CPU_EPS = 0.01

#: 各阶段的看门狗默认秒数（配置项 `rvc.<阶段>_watchdog_s`，0 = 该阶段关掉）。
#:
#: **必须按阶段配，不许一个值套所有阶段**（那是「10 秒误杀下载」的病根）：
#:   · probe   解释器自检只 import sys，正常 0.06 秒 → 10 秒足够；
#:   · fetch   下载/分离是**网络 I/O**：既不出输出、也不烧 CPU 是正常的，
#:             默认**关掉**看门狗，只靠墙钟 rvc.fetch_timeout_s（1800 秒）兜底；
#:   · convert 音转音光 import torch 就要 20+ 秒，还要读 1.2GB 权重 → 180 秒；
#:   · sing    唱歌脚本还要先起 TTS → 120 秒。
_STAGE_WATCHDOG_DEFAULTS = {
    "probe": 10.0,
    # 下载/分离：这是**停滞窗口**（连续这么久毫无进展才判死），不是「启动多久」。
    # 健康的下载 1-2 秒就会打出第一行进度；真卡死时（实测：CPU 0、只读了 100KB、
    # 界面一直「下载中」）只有墙钟兜底 → 主人干等半小时。给 120 秒。
    "fetch": 120.0,
    "convert": 180.0,
    "sing": 120.0,
}

#: 缓存 kernel32 和它用到的 ctypes 结构（只在 Windows 上用，按需导入）
_KERNEL32 = None
_FILETIME = None
_PROCESSENTRY32 = None


def _kernel32():
    """Windows 的 kernel32（连签名和结构一起备好）。

    不设 argtypes/restype 会把 64 位句柄截成 32 位 —— 读出来全是错的
    （「CPU 一直是 0」这类怪现象一个都不许靠猜，签名必须写全）。
    """
    global _KERNEL32, _FILETIME, _PROCESSENTRY32
    import ctypes
    from ctypes import wintypes
    if _FILETIME is None:
        class _FileTime(ctypes.Structure):
            _fields_ = [("low", wintypes.DWORD), ("high", wintypes.DWORD)]
        _FILETIME = _FileTime
    if _PROCESSENTRY32 is None:
        class _ProcessEntry32(ctypes.Structure):
            _fields_ = [("dwSize", wintypes.DWORD),
                        ("cntUsage", wintypes.DWORD),
                        ("th32ProcessID", wintypes.DWORD),
                        ("th32DefaultHeapID", ctypes.c_void_p),
                        ("th32ModuleID", wintypes.DWORD),
                        ("cntThreads", wintypes.DWORD),
                        ("th32ParentProcessID", wintypes.DWORD),
                        ("pcPriClassBase", ctypes.c_long),
                        ("dwFlags", wintypes.DWORD),
                        ("szExeFile", wintypes.WCHAR * 260)]
        _PROCESSENTRY32 = _ProcessEntry32
    if _KERNEL32 is None:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = ctypes.c_void_p
        k32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int,
                                    ctypes.c_uint32]
        k32.GetProcessTimes.restype = ctypes.c_int
        k32.GetProcessTimes.argtypes = [ctypes.c_void_p] + [
            ctypes.POINTER(_FILETIME)] * 4
        k32.CloseHandle.restype = ctypes.c_int
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        k32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
        k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        k32.Process32First.restype = ctypes.c_int
        k32.Process32First.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(_PROCESSENTRY32)]
        k32.Process32Next.restype = ctypes.c_int
        k32.Process32Next.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(_PROCESSENTRY32)]
        _KERNEL32 = k32
    return _KERNEL32


def _proc_cpu_seconds(pid: int) -> Optional[float]:
    """读一个子进程累计吃掉的 CPU 秒数（读不到返回 None）。

    看门狗靠它区分「慢」和「卡」：真在算的进程 CPU 一直涨，被拦在启动上的
    进程一点不动。只用标准库（ctypes），**不新增依赖**；读不到就让看门狗
    退化成只看输出（宁可少杀，也不误杀）。
    """
    try:
        if os.name == "nt":
            import ctypes
            k32 = _kernel32()
            # PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            handle = k32.OpenProcess(0x1000, False, int(pid))
            if not handle:
                return None
            try:
                buf = [_FILETIME(), _FILETIME(), _FILETIME(), _FILETIME()]
                ok = k32.GetProcessTimes(
                    handle, *[ctypes.byref(x) for x in buf])
                if not ok:
                    return None
            finally:
                k32.CloseHandle(handle)
            total = 0
            for t in buf[2:]:   # kernel + user（前两个是创建/退出时间）
                total += (t.high << 32) | t.low
            return total * 1e-7   # FILETIME 是 100 纳秒一格
        stat = Path("/proc/%d/stat" % int(pid)).read_text(
            encoding="utf-8", errors="replace")
        fields = stat.rsplit(")", 1)[-1].split()
        ticks = int(fields[11]) + int(fields[12])
        return ticks / float(os.sysconf("SC_CLK_TCK"))
    except Exception:  # noqa: BLE001
        return None


def _proc_map() -> dict:
    """一次系统快照：{pid: (父 pid, 线程数)}。

    看门狗要靠它把**整棵子树**的 CPU 加起来 —— RVC venv 里的 python.exe
    其实是个启动器：它自己 CPU 永远是 0，真正的解释器是它的**子进程**
    （本机实测：直子进程 pid 的 CPU 一直 0.0，子进程那边从 0.09 一路涨）。
    只看直子进程的 CPU 会把正经跑着的推理误判成卡死。
    """
    out: dict = {}
    try:
        if os.name == "nt":
            import ctypes
            k32 = _kernel32()
            snap = k32.CreateToolhelp32Snapshot(0x2, 0)   # TH32CS_SNAPPROCESS
            if not snap or snap == ctypes.c_void_p(-1).value:
                return out
            try:
                entry = _PROCESSENTRY32()
                entry.dwSize = ctypes.sizeof(_PROCESSENTRY32)
                ok = k32.Process32First(snap, ctypes.byref(entry))
                while ok:
                    out[int(entry.th32ProcessID)] = (
                        int(entry.th32ParentProcessID), int(entry.cntThreads))
                    ok = k32.Process32Next(snap, ctypes.byref(entry))
            finally:
                k32.CloseHandle(snap)
            return out
        for name in os.listdir("/proc"):
            if not name.isdigit():
                continue
            try:
                stat = Path("/proc/" + name + "/stat").read_text(
                    encoding="utf-8", errors="replace")
                fields = stat.rsplit(")", 1)[-1].split()
                out[int(name)] = (int(fields[1]), int(fields[17]))
            except Exception:  # noqa: BLE001
                continue
    except Exception:  # noqa: BLE001
        return out
    return out


def _tree_cpu_seconds(pid: int, procs: Optional[dict] = None) -> Optional[float]:
    """这个进程**和它整棵子树**累计吃掉的 CPU 秒数（一个都读不到 → None）。"""
    procs = _proc_map() if procs is None else procs
    kids: dict = {}
    for cur, (parent, _threads) in procs.items():
        kids.setdefault(parent, []).append(cur)
    total, seen, got = 0.0, set(), False
    stack = [int(pid)]
    while stack:
        cur = stack.pop()
        if cur in seen:
            continue
        seen.add(cur)
        cpu = _proc_cpu_seconds(cur)
        if cpu is not None:
            total += cpu
            got = True
        stack.extend(kids.get(cur, []))
    return total if got else None


def _tree_pids_threads(pid: int, procs: Optional[dict] = None) -> tuple:
    """这个进程**整棵子树**的 (进程 pid 集合, 线程总数)。

    看门狗的第③路活性靠它：下载/分离是网络 I/O，不出输出也不烧 CPU，
    但底下（ffmpeg、pymss）会再拉起进程接着干 —— **树里冒出新的进程或
    新的线程，就是有东西在干活**，不许判死。读不到就返回空集合（那种
    情况让另外两路活性说话）。
    """
    procs = _proc_map() if procs is None else procs
    kids: dict = {}
    for cur, (parent, _threads) in procs.items():
        kids.setdefault(parent, []).append(cur)
    pids, threads = set(), 0
    stack = [int(pid)]
    while stack:
        cur = stack.pop()
        if cur in pids:
            continue
        pids.add(cur)
        entry = procs.get(cur)
        if entry is not None:
            try:
                threads += int(entry[1] or 0)
            except (TypeError, ValueError, IndexError):
                pass
        stack.extend(kids.get(cur, []))
    return pids, threads


def _pid_alive(pid: int) -> bool:
    """这个 pid 还活着吗（回收孤儿任务用）。

    探不了就当它还活着 —— 宁可把任务留在 pending（界面到点会说超时），
    也不许因为探测失败把别人正在跑的任务标成失败。
    """
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    try:
        if os.name == "nt":
            k32 = _kernel32()
            handle = k32.OpenProcess(0x1000, False, pid)
            if not handle:
                return False
            k32.CloseHandle(handle)
            return True
        os.kill(pid, 0)
        return True
    except Exception:  # noqa: BLE001
        return True


def _fd_size(handle) -> int:
    """一个临时文件当前写到多少字节（子进程直接写 fd，fstat 看得到）。"""
    try:
        return int(os.fstat(handle.fileno()).st_size)
    except Exception:  # noqa: BLE001
        return 0


def _drain_lines(handle, pos: int, partial: str, on_line) -> tuple:
    """把子进程**新写出来**的完整行喂给 on_line（用来报阶段）。

    返回 (读到的位置, 半行残留)。on_line 出错不许影响子进程。
    """
    try:
        size = _fd_size(handle)
        if size <= pos:
            return pos, partial
        handle.seek(pos)
        chunk = handle.read(size - pos)
        pos = handle.tell()
    except Exception:  # noqa: BLE001
        return pos, partial
    partial += chunk or ""
    lines = partial.split("\n")
    partial = lines.pop()
    for line in lines:
        try:
            on_line(line)
        except Exception:  # noqa: BLE001
            pass
    return pos, partial


def _kill_tree(proc) -> None:
    """杀掉一个子进程**和它派生的孙进程**（失败不抛 —— 收尾不该再出错）。"""
    if proc is None:
        return
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                           capture_output=True, timeout=60)
        else:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except Exception as e:  # noqa: BLE001
        log.warning("杀进程树失败：%s", e)
    try:
        proc.kill()
    except Exception:  # noqa: BLE001
        pass


def _run_proc(cmd, *, cwd=None, env=None, timeout: float = 300.0,
              startup_watchdog_s: float = 0.0, label: str = "子进程",
              on_line=None, stage="", config_key: str = "") -> tuple:
    """跑一个子进程并收它的输出。返回 (返回码, stdout, stderr)。

    返回码 = PROC_TIMEOUT（-1）：墙钟超时（跑出过东西，只是太慢）→ 杀树；
    返回码 = PROC_STARTUP_STUCK（-2）：启动看门狗判卡死 → 杀树。
    两种情况 stderr 末尾都有一句人话原因（以 [超时] / [启动看门狗] 开头）。

    startup_watchdog_s：这个阶段的看门狗（秒）。0 = 这一阶段关掉（老行为）。
        启动后这么多秒内**三路活性全无** → 判卡死：
          一个字节都没输出、② 整棵子树 CPU 没涨、③ 子树里没冒出
          新进程/新线程。任一成立就**永久撤掉**看门狗（慢的进程不该被砍）。
        秒数**按阶段**取（见 _STAGE_WATCHDOG_DEFAULTS / _stage_watchdog_s）。
    label：报错时怎么称呼它（「RVC 解释器」「下载脚本」…），主人看得懂。
    on_line：可选回调，每读到一行新输出调一次（用来报「转码中 / 分离中」）。
    stage：判死时告诉主人**卡在哪个阶段**（「下载」「转码」「人声分离」
        「音转音」…）。可以传一个无参函数 —— 拉取脚本是一条进程干好几段，
        阶段要等它跑起来才知道。
    config_key：这个阶段对应的配置项名（写进 error，方便主人以后放宽）。
    """
    _check_cancelled()
    from app.core.platform.orphan_cleanup import owned_process_env
    kwargs = dict(cwd=cwd, env=owned_process_env(env))
    if os.name == "nt":
        kwargs["creationflags"] = getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        kwargs["start_new_session"] = True
    # **输出落临时文件，不接 PIPE**：
    # PIPE 缓冲区只有 64KB，而我们在 communicate() 里**只在进程结束后**才读 ——
    # 子进程（RVC 推理）一路打输出就把管道写满 → 它自己阻塞 → 永远等不到结束
    #（本机实测：同一个合成，直接调 34 秒能完，走 MCP 卡到 600 秒超时）。
    import tempfile
    out_f = tempfile.NamedTemporaryFile(prefix="pet_proc_out_", suffix=".log",
                                       delete=False, mode="w+", encoding="utf-8",
                                       errors="replace")
    err_f = tempfile.NamedTemporaryFile(prefix="pet_proc_err_", suffix=".log",
                                       delete=False, mode="w+", encoding="utf-8",
                                       errors="replace")
    kwargs["stdout"] = out_f
    kwargs["stderr"] = err_f
    # **stdin 必须断开**：语音 server 自己的 stdin 是 MCP 的 JSON-RPC 管道，
    # 子进程默认会继承它。实测（用 app 自己的 MCPStdioClient 起 server 点 5 次歌）：
    # 继承管道时 5/5 全部冻死在启动（CPU 0、0 字节、无输出）；
    # 从普通命令行直接 spawn 则 4 秒下完 5MB —— 差别就在这条继承的 stdin。
    # RVC / ffmpeg 都不需要 stdin，直接给 DEVNULL。
    kwargs["stdin"] = subprocess.DEVNULL
    proc = subprocess.Popen([str(c) for c in cmd], **kwargs)
    started = time.time()
    watchdog = max(0.0, float(startup_watchdog_s or 0.0))
    armed = watchdog > 0.0          # 看门狗是否启用（语义见下）
    stuck = False
    timed_out = False
    cancelled = False
    pos, partial = 0, ""
    # 活性的第③路要基线：启动时就有的进程/线程不算「新冒出来的」
    first_tick = True
    base_pids: set = set()
    base_threads = 0
    # **停滞窗口**（不是「启动看门狗」）：每次看到进展就把计时推到现在；
    # 连续 watchdog 秒毫无进展才判死。以前是「见到一次进展就永久撤掉」，
    # 结果子进程打完第一行「下载开始」就冻住时，看门狗再也不管——
    # 主人实测：卡了 5 分钟、CPU 0、只读了 100KB，界面上一直「下载中」。
    last_progress = started
    last_out_size = 0
    last_cpu = 0.0
    try:
        while True:
            if _cancelled():
                cancelled = True
                break
            elapsed = time.time() - started
            remaining = float(timeout) - elapsed
            if remaining <= 0:
                timed_out = True
                break
            if armed:
                step = min(_PROC_POLL_S, remaining)
            elif on_line is not None:
                step = min(0.5, remaining)      # 有人要进度 → 细粒度看
            else:
                step = remaining                # 没人要看 → 一次等完
            try:
                proc.wait(timeout=min(step, 0.2) if getattr(_JOB_STAGE, "cancelled", None) else step)
                break
            except subprocess.TimeoutExpired:
                pass
            if on_line is not None:
                pos, partial = _drain_lines(out_f, pos, partial, on_line)
            if armed:
                # 三路任一有进展就算活着：有输出 / 整棵子树 CPU 涨了 /
                # 子树里冒出了新进程或新线程（下载、分离这类纯 I/O 阶段
                # 就靠第①③路，它们本来就不烧 CPU）
                cpu = _tree_cpu_seconds(proc.pid)
                pids, threads = _tree_pids_threads(proc.pid)
                if first_tick:
                    base_pids, base_threads = set(pids), threads
                    first_tick = False
                size = _fd_size(out_f) + _fd_size(err_f)
                fresh_proc = bool(pids - base_pids)
                fresh_thread = threads > base_threads
                progressed = (size > last_out_size
                              or (cpu is not None and cpu > last_cpu + _PROC_CPU_EPS)
                              or fresh_proc or fresh_thread)
                if progressed:
                    # 有进展 → 把停滞计时推到现在（慢 ≠ 卡；但「停住」要能抓）
                    last_progress = time.time()
                    last_out_size = size
                    last_cpu = cpu if cpu is not None else last_cpu
                    base_pids, base_threads = set(pids), threads
                elif time.time() - last_progress >= watchdog:
                    stuck = True
                    break
    finally:
        if stuck or timed_out or cancelled:
            _kill_tree(proc)
            try:
                proc.wait(timeout=15)
            except Exception:  # noqa: BLE001
                pass
    out, err = "", ""
    try:
        out_f.seek(0)
        err_f.seek(0)
        out = out_f.read()
        err = err_f.read()
    except Exception:  # noqa: BLE001
        pass
    finally:
        for f in (out_f, err_f):
            try:
                f.close()
                os.unlink(f.name)
            except Exception:  # noqa: BLE001
                pass
    if cancelled:
        raise JobCancelled("任务已取消")
    if stuck:
        # 这句要**看得懂**，而且要**不误导**：
        #   · 说清是**哪个阶段**（下载 / 转码 / 人声分离 / 音转音）——
        #     「CPU 也没动」对下载这种网络 I/O 阶段毫无意义，别再拿它当解释；
        #   · 说清这是**被判无进展而放弃**，不是跑完了（主人不会以为唱好了）；
        #   · 给出**可调的配置项名**，以后想放宽照着改就行。
        try:
            stage_txt = stage() if callable(stage) else str(stage or "")
        except Exception:  # noqa: BLE001
            stage_txt = ""
        stage_txt = (stage_txt or "").strip()
        head = "%s启动后 %d 秒没有任何进展（0 字节输出、整棵进程树 CPU 没涨、" \
               "也没有出现新进程/新线程）" % (label,
                                         max(1, int(round(watchdog))))
        if stage_txt:
            head = "阶段「%s」：%s" % (stage_txt, head)
        key = config_key or "rvc.%s_watchdog_s" % (stage_txt or "fetch")
        return PROC_STARTUP_STUCK, out or "", (err or "") + (
            "\n[启动看门狗] %s → 判定卡死；**这次是被判定无进展而放弃，"
            "不是跑完了**（已经把它整棵进程树都杀掉，这次不会有产物）。"
            "两种可能：① 它被拦在启动上（杀毒软件实时扫描 / 加载器拦截），"
            "那就换台机器或关掉实时扫描再试；② 这一段本来就慢（首次加载 "
            "torch 要 20 秒以上），那就把 %s 调大（0 = 这一阶段关掉看门狗，"
            "只靠墙钟超时兜底）。" % (head, key))
    if timed_out:
        tail = [x for x in ((out or "") + (err or "")).splitlines() if x.strip()][-3:]
        detail = ("\n[它最后说了] " + " / ".join(tail)) if tail else ""
        return PROC_TIMEOUT, out or "", (err or "") + (
            "\n[超时] 超过 %d 秒还没结束，已把整棵进程树都杀掉。%s"
            % (int(timeout), detail))
    return proc.returncode, out or "", err or ""


def _proc_reason(err: str) -> str:
    """从 _run_proc 的 stderr 里挑出那句人话原因（看门狗 / 超时）。

    调用方要把原因给人看，别把整段 [它最后说了] 都糊上去。
    """
    lines = [x.strip() for x in str(err or "").splitlines() if x.strip()]
    for line in reversed(lines):
        for tag in ("[启动看门狗] ", "[超时] "):
            if line.startswith(tag):
                return line[len(tag):].strip()
    return lines[-1][:300] if lines else ""


def _stage_watchdog_s(rvc: dict, stage: str) -> float:
    """某个阶段的看门狗秒数（`rvc.<阶段>_watchdog_s`，0 = 这一阶段关掉）。

    分阶段是必须的：同一个秒数套在「探针」和「下载」上必然误杀 ——
    探针 0.06 秒就该跑完，而下载 10 秒没输出完全是正常的（网络 I/O）。
    默认值见 _STAGE_WATCHDOG_DEFAULTS。
    """
    stage = str(stage or "").strip().lower()
    default = _STAGE_WATCHDOG_DEFAULTS.get(stage, 0.0)
    return max(0.0, _num((rvc or {}).get("%s_watchdog_s" % stage), default))


def _stage_watchdog_key(stage: str) -> str:
    """该阶段看门狗的配置项全名（写进 error，主人照着这一行就能改）。"""
    return "rvc.%s_watchdog_s" % str(stage or "").strip().lower()


# ---------------------------------------------------------------------------
# 语音产物的**结构化旁路文件**（给界面用，不给模型看）
# ---------------------------------------------------------------------------
#
# 为什么不在工具结果文本里塞路径 / 时长的结构化字段：
#   工具结果文本是**给模型看的**，必须保持人话原样（模型看见机器标记
#   就会被带偏，主人也会看到一串乱码）。所以结构化信息走**旁路文件**：
#   语音产物落盘时，顺手在同一个目录写一份 <产物名>.voice.json，
#   里面是准确的路径 / 时长 / 体积。模型永远看不见它，界面拿得到。
#
# 约定（生产端写、界面端读，两边必须一致）：
#   · 文件名 = 产物文件名 + VOICE_META_SUFFIX
#   · 内容 = {"kind", "path", "file_name", "duration", "size", "created", "text"}

#: 语音产物旁路文件的后缀。
VOICE_META_SUFFIX = ".voice.json"


def voice_out_dir(cfg: Optional[dict] = None) -> Path:
    """语音产物目录（绝对路径）。

    生产端和界面端共用这一个函数 —— 两边各自算目录一定会算歪，
    界面就找不到语音产物了。
    """
    return _out_dir(cfg if cfg is not None else _cfg())


def write_voice_meta(wav_path: Path, kind: str, duration: float,
                     size: int, text: str = "") -> Optional[Path]:
    """给语音产物写一份结构化旁路文件（.voice.json）。

    写失败**不影响语音本身**：音频已经合成了，旁路文件只是给界面补一份
    准确信息（路径 / 时长 / 体积），写不动就当没有（界面会退化成
    普通工具行，不会编造路径）。
    """
    try:
        meta = {
            "kind": str(kind or ""),
            "path": str(wav_path),
            "file_name": wav_path.name,
            "duration": round(float(duration), 3),
            "size": int(size),
            "created": time.time(),
            "text": str(text or "")[:200],
        }
        out = wav_path.with_name(wav_path.name + VOICE_META_SUFFIX)
        out.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        return out
    except Exception as e:  # noqa: BLE001
        log.warning("写语音旁路文件失败 %s：%s", wav_path, e)
        return None

# ---------------------------------------------------------------------------
# 合成任务（job）：工具**立刻**返回，合成在后台跑
# ---------------------------------------------------------------------------
#
# 为什么要有任务文件：
#   合成要跑几分钟，工具调用**不能**等（主人原话：「桌宠唱歌合成语音前
#   应该先回复的」——干等三分钟主人就走了）。所以：
#     · 工具立刻返回一句「已经受理」；
#     · 后台线程真的去合成；
#     · 合成好了 / 失败了 → 写回任务文件；
#     · 聊天窗**只盯还在 pending 的那几个任务**（不是每轮扫一遍产物目录），
#       一看到终态就把语音条 / 失败提示发到聊天里。
#
# 任务文件跟语音产物放同一个目录（voice.output_dir）：
#   名字 = <任务号> + VOICE_JOB_SUFFIX，任务号就是产物文件名的前缀
#   （<任务号>.wav）—— 两边对得上，不会认错。

#: 合成任务状态文件的后缀。
VOICE_JOB_SUFFIX = ".voicejob.json"

#: 合成任务的三种状态。
JOB_PENDING = "pending"
JOB_DONE = "done"
JOB_FAILED = "failed"
JOB_CANCELLED = "cancelled"

#: **锁分域**：轻活（speak 只调 TTS，几十兆内存、几秒）和重活
#: （sing / cover 要走 RVC：几个 GB 内存、几分钟）各用一把锁。
#:
#: 为什么必须分：早先全用一个 _VOICE_JOB_LOCK → 一场翻唱在跑的时候，
#: 主人随便说句话要 TTS 念一下，都被判「已经有一个语音合成在跑」直接失败，
#: 而那个「合成」其实是几分钟后才能好的翻唱。
_VOICE_SPEAK_LOCK = threading.Lock()    # 只要 TTS
_VOICE_HEAVY_LOCK = threading.Lock()    # 要 RVC（sing / cover 共用）

#: 重活种类（抢同一把锁 —— 它们抢的是 RVC 和显存）
_HEAVY_KINDS = ("sing", "cover")


def _job_lock(kind: str):
    """这个任务该抢哪把锁（speak = 轻活，其余都按重活算）。"""
    return _VOICE_SPEAK_LOCK if str(kind) == "speak" else _VOICE_HEAVY_LOCK


#: 抢不到锁时的排队说明（写进任务文件，界面 / 主人都看得见）
_QUEUE_NOTE = ("本机一次只跑一个重活（RVC 一次要吃好几个 GB 内存），"
               "这次先排队，轮到它才真的开始。")

#: 任务文件的写锁（心跳线程和工作线程都会写同一个文件 —— 不加锁会互相
#: 覆盖，最坏情况是「已经 done 了又被心跳写回 pending」，界面永远转圈）
_JOB_WRITE_LOCK = threading.Lock()

#: 当前线程上的「报阶段」回调（由 _start_job 在 worker 线程里装好）
_JOB_STAGE = threading.local()


class JobCancelled(Exception):
    pass


def _cancelled() -> bool:
    check = getattr(_JOB_STAGE, "cancelled", None)
    return bool(check and check())


def _check_cancelled():
    from app.modules.voice.service import voice_service_enabled
    if not voice_service_enabled():
        raise JobCancelled("语音服务已关闭")
    if _cancelled():
        raise JobCancelled("任务已取消")


def report_stage(stage: str) -> None:
    """在后台 worker 里报「现在到哪一步了」。

    下载中 / 转码中 / 分离中 / 音转音中 / 混音中 —— 写进任务文件，
    界面和主人都能看到卡在哪一步（没有任务上下文时什么也不做）。
    """
    _check_cancelled()
    fn = getattr(_JOB_STAGE, "fn", None)
    if fn is None:
        return
    try:
        fn(str(stage or ""))
    except Exception:  # noqa: BLE001
        pass


def _job_id(prefix: str) -> str:
    """合成任务号：<前缀>_<时间戳>_<4位随机>（同一秒里两次调用也不撞）。"""
    return "%s_%s_%s" % (prefix, _stamp(), uuid.uuid4().hex[:4])


def voice_job_path(job_id: str, cfg: Optional[dict] = None) -> Path:
    """合成任务状态文件的绝对路径（界面端按同一个约定找它）。"""
    return voice_out_dir(cfg) / (str(job_id) + VOICE_JOB_SUFFIX)


def _write_job(out_dir: Path, job_id: str, payload: dict) -> Optional[Path]:
    """写任务状态文件。

    先写临时文件再**原子替换** —— 界面读到的永远是完整 json（不会读到半个）。
    串行化再写一次：心跳线程和工作线程会同时写同一个任务。
    """
    with _JOB_WRITE_LOCK:
        return _write_job_file(out_dir, job_id, payload)


def _write_job_file(out_dir: Path, job_id: str, payload: dict) -> Optional[Path]:
    """真的写盘（调用方已经拿到 _JOB_WRITE_LOCK）。"""
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / (job_id + VOICE_JOB_SUFFIX)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        # 界面在轮询同一个文件：Windows 上目标文件刚被别的进程打开过时
        # os.replace 会「拒绝访问」（本机真撞到过）→ 重试几次。
        # **终态那一次写丢不得**，所以这里不省。
        last = None
        for attempt in range(5):
            try:
                tmp.replace(path)
                return path
            except OSError as e:
                last = e
                time.sleep(0.05 * (attempt + 1))
        raise last if last is not None else OSError("替换任务文件失败")
    except Exception as e:  # noqa: BLE001
        log.warning("写合成任务文件失败 %s：%s", job_id, e)
        return None


def read_voice_job(job_id: str, cfg: Optional[dict] = None) -> dict:
    """读一个合成任务的状态（读不到就返回空 dict）。"""
    try:
        path = voice_job_path(job_id, cfg)
        if not path.is_file():
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception as e:  # noqa: BLE001
        log.debug("读合成任务文件失败 %s：%s", job_id, e)
        return {}


def wait_voice_job(job_id: str, cfg: Optional[dict] = None,
                   timeout: float = 60.0) -> dict:
    """等一个合成任务跑到终态，返回任务 payload（测试 / 脚本用）。"""
    deadline = time.time() + max(0.0, float(timeout))
    payload: dict = {}
    while True:
        payload = read_voice_job(job_id, cfg)
        if str(payload.get("state") or "") in (JOB_DONE, JOB_FAILED, JOB_CANCELLED):
            return payload
        if time.time() >= deadline:
            return payload
        time.sleep(0.05)


#: 孤儿任务判定：heartbeat 超过这么多秒没动，就当上一轮进程已经没了
_ORPHAN_HEARTBEAT_TTL_S = 120.0

#: 孤儿任务的终态说明（主人看得懂：不是「合成失败了」，是「那一轮没了」）
_ORPHAN_ERROR = "上一轮进程已退出（pid 不在了），任务作废"


def _job_files(out_dir: Path) -> list:
    """产物目录里所有任务文件（**只读**，绝不顺手建目录）。"""
    try:
        if not out_dir.is_dir():
            return []
        return sorted(out_dir.glob("*" + VOICE_JOB_SUFFIX))
    except OSError:
        return []


def recover_orphan_jobs(cfg: Optional[dict] = None) -> list:
    """扫上一轮留下的 pending 任务，把「肯定已经没人管了」的标成 failed。

    语音 server 重启（主人在翻唱跑到一半时关掉桌宠、或者它崩了）之后，
    任务文件会永远停在 pending —— 聊天窗那边只能干等到超时才说
    「合成超时了」，主人根本不知道是进程没了。所以启动时扫一遍。

    判据（任一条成立就是孤儿）：
      · 记的 pid 不在了（那就是上一轮那个进程）；
      · heartbeat 超期（worker 每 2-5 秒刷一次，久不动就是死了）；
      · deadline 已经过（各阶段预算之和都不够它跑完）。
    **老任务文件兼容**：没有 pid / heartbeat / deadline 的老格式没有
    任何存活证据，同样按孤儿处理（它一定是上一轮写的）。

    返回被回收的任务号列表。只读目录、只改任务文件，**不碰音频产物**。
    """
    out = _abs((cfg if cfg is not None else _cfg()).get("output_dir")
               or "data/voice_out")
    now = time.time()
    fixed = []
    for path in _job_files(out):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        if not isinstance(payload, dict):
            continue
        if str(payload.get("state") or "") != JOB_PENDING:
            continue
        job_id = str(payload.get("id") or "").strip() or path.name[
            : -len(VOICE_JOB_SUFFIX)]
        pid = payload.get("pid")
        beat = _num(payload.get("heartbeat"), 0.0)
        deadline = _num(payload.get("deadline"), 0.0)
        why = ""
        if pid is not None and not _pid_alive(pid):
            why = _ORPHAN_ERROR
        elif beat and (now - beat) > _ORPHAN_HEARTBEAT_TTL_S:
            why = ("上一轮进程已退出（心跳停了 %d 秒），任务作废"
                   % int(now - beat))
        elif deadline and now > deadline:
            why = "上一轮进程已退出（截止时间早就过了），任务作废"
        elif pid is None and not beat and not deadline:
            why = _ORPHAN_ERROR
        if not why:
            continue
        payload.update({"state": JOB_FAILED, "stage": "", "queued": False,
                        "error": why, "updated": now, "recovered": True,
                        "recovered_at": now})
        if _write_job(out, job_id, payload) is not None:
            fixed.append(job_id)
    if fixed:
        log.info("回收了 %d 个孤儿语音任务：%s", len(fixed), "、".join(fixed[:5]))
    return fixed


def _job_budget_s(cfg: dict, kind: str) -> float:
    """这个任务最多该跑多久（各阶段预算之和）—— deadline = created + 它。

    超过它还没到终态，就说明这个任务的进程已经不正常了：
    启动时的孤儿回收、界面的超时提示都靠它，别让任务文件永远停在 pending。
    """
    rvc = _rvc_cfg(cfg)
    if str(kind) == "speak":
        return 360.0        # 一次 TTS 请求（_speak_worker 里 300 秒上限）
    return (float(rvc.get("fetch_timeout_s") or 1800.0)       # 下载 + 分离人声
            + float(rvc.get("convert_timeout_s") or 900.0)    # 音转音
            + 600.0)                                          # 找歌 / 切块 / 混音


def _touch_job(payload: dict, out_dir: Path, job_id: str, *,
               stage: Optional[str] = None) -> None:
    """刷一下任务文件的进度（stage / heartbeat）—— **不判终态**。"""
    now = time.time()
    if stage is not None:
        payload["stage"] = str(stage)
    payload["heartbeat"] = now
    payload["updated"] = now
    _write_job(out_dir, job_id, payload)


def _heartbeat(payload: dict, out_dir: Path, job_id: str, stop,
               every: float) -> None:
    """后台心跳：每 every 秒刷一次 heartbeat（只在任务还是 pending 时）。

    它只管「这个任务还活着」，**绝不改 state** —— 终态只能由工作线程写，
    否则会出现「已经 done 了又被心跳写回 pending」，界面永远转圈。
    """
    while not stop.wait(every):
        if str(payload.get("state") or "") != JOB_PENDING:
            return
        # 注意：**不要**在这里改 stage。心跳只证明线程活着，
        # 而 stage 是下载/分离进度写的；两边都写会互相覆盖（实测日志里
        # 「下载中 已 3.2 MB」和「分离中（已 1 分钟）」来回抖）。
        # 「已经等了多久」由界面按 created 自己算，见 chat_window。
        try:
            _touch_job(payload, out_dir, job_id)
        except Exception:  # noqa: BLE001
            return


def _wait_lock(lock, payload: dict, out_dir: Path, job_id: str, stop) -> bool:
    """排队等锁：抢不到就**等**（同时写「排队中」），等到 deadline 才放弃。

    早先抢不到锁是立刻判 failed —— 一场翻唱在跑的时候，主人说句话要 TTS
    念一下都会失败。现在写排队状态，轮到它自己开始。
    """
    if lock.acquire(blocking=False):
        return True
    deadline = _num(payload.get("deadline"), 0.0) or (time.time() + 600.0)
    while time.time() < deadline:
        if stop.is_set() or _cancelled():
            return False
        if lock.acquire(timeout=1.0):
            return True
        _touch_job(payload, out_dir, job_id, stage="排队中")
    return False


def _start_job(cfg: dict, kind: str, tool: str, worker, *,
               job_id: str = "", text: str = "", note: str = "",
               retry_args: Optional[dict] = None) -> str:
    """登记一个后台合成任务并**立刻**返回任务号。

    worker：无参可调用对象 → 返回 (成功?, 信息 dict)。
        成功时信息里给 path / duration / size；失败时给 error。
    job_id：不给就自己生成（给了就用它 —— 产物文件名要跟它对齐）。

    任务文件里带**可观测字段**（界面和主人都能看出「在哪儿 / 还活着没」）：
        pid        跑这个任务的 voice server 进程（重启后据此判孤儿）
        stage      现在到哪一步（排队中 / 下载中 / 音转音中 / …）
        heartbeat  最近一次心跳（worker 每 2-5 秒刷一次）
        deadline   绝对时间戳 = created + 各阶段预算之和
    **终态必写**：worker 抛异常、抢不到锁、排队超时，全都要落 done/failed，
    不许只 return（留在 pending 的任务会让聊天窗一直转圈）。
    """
    out_dir = _out_dir(cfg)
    job_id = job_id or _job_id(kind)
    now = time.time()
    lock = _job_lock(kind)
    every = max(2.0, min(5.0, _num(_rvc_cfg(cfg).get("job_heartbeat_s"), 3.0)))
    # 同一个域有人在跑 → 这次**排队**（不是立刻失败）
    queued = lock.locked()
    payload = {
        "id": job_id,
        "state": JOB_PENDING,
        "kind": kind,
        "tool": tool,
        "retry_args": dict(retry_args or {}),
        "text": str(text or ""),
        "note": str(note or ""),
        "created": now,
        "updated": now,
        "error": "",
        "path": "",
        "duration": 0.0,
        "size": 0,
        # —— 可观测字段（老任务文件没有它们，读的时候一律按「没有」处理）——
        "pid": os.getpid(),
        "stage": "排队中" if queued else "已受理",
        "heartbeat": now,
        "deadline": now + _job_budget_s(cfg, kind),
        "queued": bool(queued),
    }
    if queued:
        payload["queue_note"] = _QUEUE_NOTE
    _write_job(out_dir, job_id, payload)
    stop = threading.Event()
    from app.modules.voice.job_control import cancel_path
    cancellation = cancel_path(out_dir / (job_id + VOICE_JOB_SUFFIX))

    def _run() -> None:
        got = False
        ok, info = False, {}
        queue_timeout = ""
        _JOB_STAGE.cancelled = cancellation.exists
        _JOB_STAGE.fn = lambda s: _touch_job(payload, out_dir, job_id, stage=s)
        try:
            got = _wait_lock(lock, payload, out_dir, job_id, stop)
            if got:
                payload["queued"] = False
                payload.pop("queue_note", None)
                _touch_job(payload, out_dir, job_id, stage="已开始")
                try:
                    _check_cancelled()
                    ok, info = worker()
                except Exception as e:  # noqa: BLE001
                    ok, info = False, {"error": "内部出错：%s"
                                       % (str(e) or type(e).__name__)}
            else:
                queue_timeout = ("排队等了 %d 秒还是没轮上（前面那个重活"
                                 "一直没结束），这次放弃了。"
                                 % int(_job_budget_s(cfg, kind)))
        finally:
            _JOB_STAGE.fn = None
            _JOB_STAGE.cancelled = None
            if got:
                try:
                    lock.release()
                except Exception:  # noqa: BLE001
                    pass
            # 先停心跳、等它写完再落终态 —— 不然可能被心跳覆盖回 pending
            stop.set()
            hb.join(2.0)
        # —— 到这里一定要写终态 ——
        payload["queued"] = False
        if cancellation.exists():
            payload.update({"state": JOB_CANCELLED, "stage": "已取消",
                            "error": "任务已取消", "path": "", "duration": 0, "size": 0})
            for artifact in list(out_dir.glob(job_id + ".*")) + list(out_dir.glob(job_id + "_*.wav*")):
                if artifact.suffix in {".wav", ".mp3"} or artifact.name.endswith(VOICE_META_SUFFIX):
                    try:
                        artifact.unlink(missing_ok=True)
                    except OSError as exc:
                        log.warning("取消后清理产物失败 %s: %s", artifact, exc)
        elif queue_timeout:
            payload.update({"state": JOB_FAILED, "stage": "",
                            "error": queue_timeout})
        else:
            info = dict(info or {})
            payload.update(info)
            if ok:
                payload["state"] = JOB_DONE
                payload["stage"] = "完成"
            else:
                payload["state"] = JOB_FAILED
                payload["stage"] = ""
                payload["error"] = str(info.get("error") or "不知道是哪一步失败了")
        payload["heartbeat"] = payload["updated"] = time.time()
        _write_job(out_dir, job_id, payload)

    hb = threading.Thread(target=_heartbeat,
                          args=(payload, out_dir, job_id, stop, every),
                          daemon=True, name="voice-hb-%s" % job_id)
    hb.start()
    threading.Thread(target=_run, daemon=True,
                     name="voice-job-%s" % job_id).start()
    return job_id


def _accepted(job_id: str, head: str, *, hint: str = "", extra: str = "") -> dict:
    """工具的「已受理」结果：立刻返回，并把**两段式**说清楚。

    head  —— 在做什么（给主人看的人话）
    hint  —— **参考说法**（几个不同长度的例子）。模型**不许照抄**：用户实测过
              「每次都是同一句『我去唱一下，等我一会儿』」的复读机感。
    extra —— 补充说明（音色 / 会不会是清唱版 …）
    """
    lines = [
        head,
        "**现在还没好** —— 请**立刻**回复主人一句，**不要说已经做好了**。",
    ]
    if hint:
        lines.append(
            "**别照抄**下面这句示例（原样复述就是复读机）：用你自己的话，"
            "**每次换种说法**（句式、长短都换一换，别每句都一样）—— " + hint)
    else:
        lines.append("用自己的话回，别每句都一样。")
    lines.append(
        "合成好了聊天窗会自己冒出语音条，主人**点一下**才放（不会自动出声）；"
        "没合成出来也会如实说失败。")
    if extra:
        lines.append(extra)
    lines.append("任务号：%s" % job_id)
    return _ok(" ".join(lines))


# ---------------------------------------------------------------------------
# 本机资产盘点（绝不下载）
# ---------------------------------------------------------------------------

def _rvc_cfg(cfg: dict) -> dict:
    return (cfg.get("rvc") or {}) if isinstance(cfg.get("rvc"), dict) else {}


def _rvc_root(cfg: dict) -> Path:
    """优先用配置的推理程序。只含权重的 models/rvc 不算运行环境。"""
    configured = _abs(_rvc_cfg(cfg).get("root") or "")
    if (configured / "infer").is_dir():
        return configured
    local = _abs("models/rvc")
    for root in (local, local / "Retrieval-based-Voice-Conversion-WebUI-main"):
        if (root / "infer/vc/pipeline.py").is_file():
            return root
    return configured


def _rvc_program_missing(cfg: dict, *, cover=False) -> list[str]:
    root = _rvc_root(cfg)
    paths = ["configs/config.py", "infer/vc/modules.py", "infer/vc/pipeline.py",
             "infer/audio.py", "infer/rmvpe.py"]
    if cover:
        paths.append("infer/cli.py")
        if _separate_model(cfg)[0] is not None:
            paths.append("tools/pymss/cli.py")
    return [part for part in paths if not (root / part).is_file()]


def _rvc_weight_path(cfg: dict) -> Path:
    """显式路径优先，文件名依次匹配项目音色库和外部安装目录。"""
    model = Path(str(_rvc_cfg(cfg).get("model") or "da_fei_yu.pth"))
    if model.is_absolute():
        return model
    configured = _abs(str(model))
    if configured.is_file():
        return configured
    local = _abs("models/rvc/weights") / model.name
    if local.is_file():
        return local
    return _rvc_root(cfg) / "assets/weights" / model.name


def _rvc_models(cfg: dict) -> list[Path]:
    weight = _rvc_weight_path(cfg)
    paths = {}
    for folder in (_abs("models/rvc/weights"), _rvc_root(cfg) / "assets/weights"):
        for path in sorted(folder.glob("*.pth")):
            if path.is_file():
                paths.setdefault(path.name.casefold(), path)
    if weight.is_file():
        paths[weight.name.casefold()] = weight
    return list(paths.values())


def _rvc_python(cfg: dict) -> Path:
    r"""优先使用配置的 RVC 解释器，路径失效时检查本机的独立 RVC 环境。

    绝**不**回退到 PATH 上的 python：本机出过一次「用 E:\Python\python.exe
    跑 RVC」—— 那个解释器装不下 RVC 的依赖，进程起来就卡在等 CPU，
    白占 4.2 GB 内存，桌宠整个被拖死。
    """
    raw = str(_rvc_cfg(cfg).get("python") or "").strip()
    if not raw:
        return _find_local_rvc_python(cfg) or Path("")
    p = _abs(raw)
    if p.is_file():
        return p
    # 配置里的路径不存在 → **自愈**：在本机已知位置里找一遍
    # （手写少一个反斜杠就会变成 E:\AIRVC\…，真实是 E:\AI\RVC\…）
    alt = _find_local_rvc_python(cfg)
    if alt is not None:
        if str(alt) not in _RVC_PYTHON_FALLBACK_WARNED:
            _RVC_PYTHON_FALLBACK_WARNED.add(str(alt))
            log.warning("配置的 RVC 解释器不存在（%s），改用本机找到的：%s",
                        p, alt)
        return alt
    return p


#: 解释器自检结果的缓存，按解释器路径。
# 存 (result_tuple, timestamp) —— 失败结果按 _RVC_CHECK_FAIL_TTL_S 过期，
# 成功结果永不过期（一旦能跑就稳定了）。
#
# **失败一定要缓存久一点**（默认 15 分钟，可配 rvc.probe_fail_ttl_s）：
# 探针一旦卡死，每次重探都要再起一个注定卡住的进程、再冻满一个超时 ——
# 缓存 60 秒等于每分钟再冻一次，「语音假死」就是这样反复出现的。
_RVC_PYTHON_CHECK: dict = {}

#: 失败缓存的 TTL（秒）—— 默认 900（15 分钟），配置 rvc.probe_fail_ttl_s 可改
_RVC_CHECK_FAIL_TTL_S = 900.0

#: probe 命令的**墙钟上限**（秒）—— probe 只 import sys，正常 0.1-2 秒。
# 真正按下限卡住它的是**分阶段看门狗**（rvc.probe_watchdog_s，默认 10 秒
# 三路活性全无就判卡死；默认值表见 _STAGE_WATCHDOG_DEFAULTS）。
_RVC_PROBE_TIMEOUT_S = 30.0

#: RVC 自检的后台线程（不中途杀它 → 不留坏 CUDA 上下文）
_RVC_WARM_THREAD = None

#: 已经提示过「配置路径不对、已自愈」的路径（别刷屏）
_RVC_PYTHON_FALLBACK_WARNED: set = set()


def _rvc_env(cfg: dict) -> dict:
    r"""跑 RVC 用的环境变量。

    **PATH 最前面放 RVC venv 的 Scripts 目录** —— 这一步不能省：
    infer.cli 内部会**再 spawn 一个 "python"**（本机现场抓到过：
    它抓到的是 PATH 第 3 位的 E:\Python\python.exe，不是配置里那个 venv）。
    那个解释器装不下 RVC 的依赖 → 孙子进程卡死 → 父亲 infer.cli 等它 →
    我们 spawn 的 infer.cli 不退 → **voice server 的主循环被占死**，
    后面所有工具调用全排队挂死（主人每条消息都要等 5 分钟）。

    把 venv 放到 PATH 最前面，内部 spawn 抓到的就是**对的那个**解释器。
    """
    env = dict(os.environ)
    py = _rvc_python(cfg)
    if py.parent.is_dir():
        env["PATH"] = str(py.parent) + os.pathsep + env.get("PATH", "")
    # **device=cpu → 把 GPU 藏起来**（CUDA_VISIBLE_DEVICES=""）：
    # 本机 8GB 卡上 GPT-SoVITS 常驻占 6.1GB，RVC 自己要 1.26GB →
    # 挤不进显存就卡死在 CUDA 初始化（合成永远不出声，直到超时）。
    # 走 CPU 稳定得多，只是慢一点（合成在后台跑，主人不受影响）。
    if str(cfg.get("device") or "cpu").strip().lower() == "cpu":
        env["CUDA_VISIBLE_DEVICES"] = ""
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    # **必须清掉继承来的 PYTHONPATH，只留 RVC 根**：
    # 桌宠主进程的 PYTHONPATH 里带着项目的 .local-packages，那里面有一份 numpy；
    # 被继承后 RVC venv 的 torch 会 import 到那份 numpy 并直接炸：
    #   ImportError: Error importing numpy ... No module named 'numpy._core._multiarray_umath'
    # 实测：人声分离（在 rvc_fetch 里）和音转音（在 infer.cli 里）都会因此失败。
    _root = _rvc_root(cfg)
    env.pop("PYTHONHOME", None)
    env["PYTHONPATH"] = str(_root)
    env["RVC_ROOT"] = str(_root)
    env["RVC_PYTHON"] = str(py)
    env["RVC_ASSETS_ROOT"] = str(_abs("models/rvc"))
    env["weight_root"] = str(_rvc_weight_path(cfg).parent)
    for var, folder in (("rmvpe_root", "rmvpe"), ("outside_index_root", "indices")):
        local = _abs("models/rvc") / folder
        if local.is_dir():
            env[var] = str(local)
    return env



def _find_local_rvc_python(cfg: dict) -> Optional[Path]:
    r"""在本机已知的几个位置里找 RVC 解释器（配置路径写错时的自愈）。

    背景：配置里那条路径**手写少一个反斜杠**就会变成 E:\AIRVC\… 这种，
    而真实位置是 E:\AI\RVC\… —— 找不到就永远「合成失败」，还看不出原因。
    这里只在本机磁盘上找，**不下载、不安装**。
    """
    cands = []
    root = _rvc_root(cfg)
    if (root / "infer").is_dir():
        cands.extend(root / name / "Scripts/python.exe" for name in (".venv", "venv"))
        cands.append(root / "runtime/python.exe")
    if _rvc_cfg(cfg).get("root") or (root / "infer").is_dir():
        # E:\AI\RVC\Retrieval-...\ → E:\AI\RVC\venv\Scripts\python.exe
        cands.append(root.parent / "venv" / "Scripts" / "python.exe")
    cands += [
        Path(r"E:\AI\RVC\venv\Scripts\python.exe"),
        Path(r"E:\AIRVC\venv\Scripts\python.exe"),
    ]
    for c in cands:
        try:
            if c.is_file():
                return c
        except OSError:
            continue
    return None

def _check_rvc_python(cfg: dict, timeout: float = 0.0) -> tuple:
    """轻量检查独立解释器是否存在且能启动，不加载模型或初始化 CUDA。

    timeout: 0 = 用默认 probe 短超时（_RVC_PROBE_TIMEOUT_S）；
             > 0 = 调用方显式指定（_warm_rvc_check 里用 300s 允许冷启动慢）。
    """
    py = _rvc_python(cfg)
    if not py.is_file():
        # 配置里的路径不存在（**常见：手写时少了个反斜杠**，比如把
        # E:\AI\RVC 写成 E:\AIRVC）→ 在本机已知的几个位置里找一遍，
        # 找到就用它并记一条警告；找不到才报错。
        alt = _find_local_rvc_python(cfg)
        if alt is not None:
            log.warning("配置的 RVC 解释器不存在（%s），改用本机找到的：%s",
                        py, alt)
            py = alt
        else:
            return False, ("RVC 解释器不在本机：%s（不会回退到 PATH 上的 python，"
                           "也不会下载或安装任何东西）" % py)
    key = str(py)
    cached = _RVC_PYTHON_CHECK.get(key)
    if cached is not None:
        result, ts = cached
        # 成功结果永不过期；失败结果按失败 TTL（默认 15 分钟，可配）过期
        fail_ttl = max(60.0, _num(_rvc_cfg(cfg).get("probe_fail_ttl_s"),
                                  _RVC_CHECK_FAIL_TTL_S))
        ok_flag = result[0]
        if ok_flag or (time.time() - ts) < fail_ttl:
            return result
        # 过期了，删掉重查
        del _RVC_PYTHON_CHECK[key]
    # **只 import sys，不要 import torch**：torch 会初始化 CUDA，占显存。
    # 自检跟真正的合成并发跑时，两个 CUDA 上下文抢显存 → 合成卡在
    # CUDA 初始化上（本机实测：合成从 34 秒拖到 600 秒超时，脚本一个字
    # 都没输出就卡住）。torch 装没装，让 RVC 脚本自己的报错说话。
    #
    # **同一个任务里不重试第二次**：探针卡死时再试一次还是卡，主人只会
    # 多等一个超时（早先 MAX_ATTEMPTS=2 就是这么把假死拉长的）。
    # 失败就进失败缓存（默认 15 分钟不再探），把时间还给真正要干的事。
    probe_watchdog = _stage_watchdog_s(_rvc_cfg(cfg), "probe")
    probe_timeout = timeout if timeout > 0 else _RVC_PROBE_TIMEOUT_S
    probe = "import sys; print(sys.executable)"
    t0 = time.time()
    log.info("RVC probe：python=%s timeout=%.0fs watchdog=%.0fs",
             py, probe_timeout, probe_watchdog)
    try:
        code, out, err = _run_proc([str(py), "-c", probe], timeout=probe_timeout,
                                   startup_watchdog_s=probe_watchdog,
                                   label="RVC 解释器",
                                   stage="解释器自检",
                                   config_key=_stage_watchdog_key("probe"))
    except Exception as e:  # noqa: BLE001
        log.warning("RVC probe 异常（%.2fs）：%s", time.time() - t0,
                    str(e) or type(e).__name__)
        result = (False, "RVC 解释器跑不起来：%s（%s）"
                  % (py, str(e) or type(e).__name__))
    else:
        elapsed = time.time() - t0
        if code == 0:
            log.info("RVC probe OK（%.2fs）：%s", elapsed,
                     (out or "").strip()[:80])
            result = (True, "就绪（%s）" % py)
            _RVC_PYTHON_CHECK[key] = (result, t0)
            return result
        if code == PROC_STARTUP_STUCK:
            # 卡死：进程起来了但一步都不走（杀软/加载器拦在启动上）
            log.warning("RVC probe 判卡死（%.1fs 毫无进展）", elapsed)
            result = (False, "%s（这个解释器被拦在启动上，"
                             "关掉实时扫描或换台机器再试）" % _proc_reason(err))
        elif code == PROC_TIMEOUT:
            log.warning("RVC probe 超时（%.0fs）", elapsed)
            result = (False, "RVC 解释器启动超时：%s（等了 %.0f 秒还没起来）"
                      % (py, probe_timeout))
        else:
            # 非超时的非零返回码 → 硬错误（import 失败、DLL 缺失等）
            detail = (err or "").strip().splitlines()
            log.warning("RVC probe 非零返回码 %s（%.2fs）：%s", code, elapsed,
                        detail[-1][:200] if detail else "（没有输出）")
            result = (False, "RVC 解释器跑不起来：%s（返回码 %s，%s）"
                      % (py, code, detail[-1][:200] if detail else "没有输出"))
    log.warning("RVC probe 失败（%d 秒内不再重试）：%s",
                int(_RVC_CHECK_FAIL_TTL_S), result[1])
    _RVC_PYTHON_CHECK[key] = (result, time.time())
    return result


def _rvc_probe_state(cfg: dict) -> tuple:
    """解释器自检**最后一次**的结论：('unknown'|'ok'|'timeout'|'failed', 时间戳, 说明)。

    面板必须说真话：`python.exe` 在磁盘上（exists）和「它真的跑得起来」
    （probe）是两件不同的事 —— 早先只看 is_file() 就报「就绪」，
    卡死在启动上的解释器也是「就绪」，主人被这块面板骗过。
    """
    key = str(_rvc_python(cfg))
    cached = _RVC_PYTHON_CHECK.get(key)
    if not cached:
        return "unknown", 0.0, "还没探过（自检只在真要跑 RVC 时做）"
    result, ts = cached
    detail = str(result[1] if len(result) > 1 else "")
    if result and result[0]:
        return "ok", float(ts), detail
    if "超时" in detail or "卡死" in detail or "没有任何输出" in detail:
        return "timeout", float(ts), detail
    return "failed", float(ts), detail


def _clock(ts: float) -> str:
    """时间戳 → HH:MM:SS（没探过就说没探过）。"""
    if not ts:
        return "没探过"
    try:
        return time.strftime("%H:%M:%S", time.localtime(float(ts)))
    except (TypeError, ValueError, OSError):
        return "没探过"


def _local_rvc_models(cfg: dict) -> list[str]:
    """本机已有的 RVC 音色权重文件名（列目录，不下载）。"""
    out = []
    for p in _rvc_models(cfg):
        try:
            out.append("%s（%s）" % (p.name, _human_kb(p.stat().st_size)))
        except OSError:
            out.append(p.name)
    return out


def _emotion_dir(cfg: dict) -> Path:
    return _abs(cfg.get("voice_dir") or "voice/大肥鱼") / "emotions"


def _local_emotions(cfg: dict) -> list:
    """本机情绪参考库：[(本地名, wav 路径, 参考文本)]。"""
    edir = _emotion_dir(cfg)
    out = []
    if not edir.is_dir():
        return out
    for wav in sorted(edir.glob("*.wav")):
        lab = wav.with_suffix(".lab")
        prompt = ""
        if lab.is_file():
            try:
                prompt = lab.read_text(encoding="utf-8", errors="replace").strip()
            except OSError:
                prompt = ""
        out.append((wav.stem, wav, prompt))
    return out


def _probe_tts(url: str, timeout: float = 4.0) -> tuple[bool, str]:
    """探活 TTS 服务。返回 (在线?, 说明)。"""
    base = url.rstrip("/")
    try:
        req = urllib.request.Request(base + "/", method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            code = resp.status
        # api_v2 的根路径返回 404，但能连上就说明服务在
        return True, "在线（HTTP %d）" % code
    except urllib.error.HTTPError as e:
        return True, "在线（HTTP %d）" % e.code
    except Exception as e:  # noqa: BLE001
        return False, "离线（%s）" % (str(e) or type(e).__name__)


# ---------------------------------------------------------------------------
# voice_speak：走本机 GPT-SoVITS
# ---------------------------------------------------------------------------

def _resolve_ref(cfg: dict, emotion: Optional[str]):
    """挑参考音频。返回 (wav 路径 or None, 参考文本, 本地情绪名, 备注)。

    - 情绪能对上本地情绪库 → 用对应的参考音频（连韵律一起换）
    - 情绪对不上 → 退回默认音色，备注里说清楚（不编，也不下载）
    - 本机一个参考音频都没有 → 返回 None（调用方报「音色不在本地」）
    """
    edir = _emotion_dir(cfg)
    note = ""
    name = ""
    if emotion:
        name = EMOTION_ALIASES.get(str(emotion).strip(), "")
        if not name:
            note = "本机没有「%s」这个情绪参考，用默认音色念了" % str(emotion).strip()
    if not name:
        default = str(cfg.get("default_emotion") or "neutral")
        name = EMOTION_ALIASES.get(default, "neutral")
        if emotion and not note:
            note = "情绪「%s」不在本机情绪库里，用默认音色念了" % str(emotion).strip()

    wav = edir / ("%s.wav" % name)
    lab = edir / ("%s.lab" % name)
    if wav.is_file():
        prompt = ""
        if lab.is_file():
            try:
                prompt = lab.read_text(encoding="utf-8", errors="replace").strip()
            except OSError:
                prompt = ""
        return wav, prompt, name, note

    # 没有情绪库 → 退回音色目录下的主参考音频
    vdir = _abs(cfg.get("voice_dir") or "voice/大肥鱼")
    for cand in sorted(vdir.glob("*_ref.wav")):
        prompt = ""
        lab2 = cand.with_suffix(".lab")
        if lab2.is_file():
            try:
                prompt = lab2.read_text(encoding="utf-8", errors="replace").strip()
            except OSError:
                prompt = ""
        return cand, prompt, name, note
    return None, "", name, note


def _speak_worker(cfg: dict, url: str, payload: dict, out: Path,
                  text: str) -> tuple:
    """后台合成一段语音。返回 (成功?, 信息)。

    失败时信息里带 error —— 聊天窗会把它如实显示成「合成失败：…」。
    """
    _check_cancelled()
    try:
        req = urllib.request.Request(
            url.rstrip("/") + "/tts",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=300) as resp:
            audio = resp.read()
    except Exception as e:  # noqa: BLE001
        return False, {"error": "合成失败：TTS 服务 %s 没响应（%s）。"
                               "本机没装好这个服务时**不会**去下载模型。"
                               % (url, str(e) or type(e).__name__)}
    if not audio or len(audio) < 100:
        return False, {"error": "合成失败：TTS 服务返回了 %d 字节，不是音频。"
                               % len(audio or b"")}
    try:
        _check_cancelled()
        out.write_bytes(audio)
    except OSError as e:
        return False, {"error": "写文件失败：%s（%s）" % (out, e)}
    size, dur = _wav_info(out)
    if size <= 0:
        return False, {"error": "写文件失败：%s 是空的。" % out}
    # 结构化旁路文件：给界面做语音条用（模型看不到它）
    write_voice_meta(out, "speak", dur, size, text)
    return True, {"path": str(out), "duration": dur, "size": size, "text": text}


def _handle_api_speak(args: dict, cfg: dict, character, text: str) -> dict:
    import asyncio
    from app.modules.voice.cloud_tts import build_cloud_tts
    from app.modules.voice.voice import emotion_to_prosody

    try:
        if character.tts_engine == "minimax":
            from app.modules.voice.minimax_tts import MiniMaxTTS
            tts = MiniMaxTTS(
                api_key=character.minimax_api_key,
                voice_id=character.minimax_voice_id,
                base_url=character.minimax_base_url, model=character.minimax_model,
                group_id=character.minimax_group_id,
                cache_dir=PROJECT_ROOT / "assets/tts_cache",
            )
        else:
            tts = build_cloud_tts(character, PROJECT_ROOT)
            if tts.cloning:
                tts._clone_data(None)
    except Exception as error:
        return _fail(str(error))
    job_id = _job_id("speak")
    out = _out_dir(cfg) / (job_id + tts.cache_ext)

    def synthesize():
        _check_cancelled()
        prosody = dict(emotion_to_prosody(args.get("emotion")))
        try:
            speed = max(0.5, min(2.0, float(args.get("speed", 1))))
            if "speed" in args:
                prosody["rate"] = f"{(speed - 1) * 100:+.0f}%"
        except (TypeError, ValueError):
            pass
        if getattr(tts, "cloning", False):
            # 与试听/自动朗读共用参考、指令及缓存，同文再次发送不重新抽样。
            if not tts.prepare(text, timeout_s=120):
                return False, {"error": "云端语音合成失败，请检查语音服务配置或网络。"}
            from app.modules.voice.voice import _cache_key, _strip_emojis
            cached = tts.cache_dir / (_cache_key(_strip_emojis(text), tts._voice_tag()) + tts.cache_ext)
            shutil.copyfile(cached, out)
        else:
            asyncio.run(tts._synthesize(text, out, prosody=prosody))
        _check_cancelled()
        size, duration = _wav_info(out)
        write_voice_meta(out, "speak", duration, size, text)
        return True, {"path": str(out), "duration": duration, "size": size, "text": text}

    _start_job(cfg, "speak", "mcp_voice_speak", synthesize,
               job_id=job_id, text=text, note="云端 " + character.tts_engine, retry_args=args)
    return _accepted(job_id, "已经受理：正在通过配置的云端语音服务合成，完成后会显示语音条。",
                     hint="先回复正在合成，不要声称已经念完。",
                     extra=("克隆模式固定参考与风格，优先保持原音色，不进行情绪变速或变调。"
                            if getattr(tts, "cloning", False) else ""))


def handle_speak(args: dict) -> dict:
    """voice_speak：使用已选云端 API，或已有本机 GPT-SoVITS。

    **立刻返回**（合成在后台跑）—— 主人要的是「桌宠先回话，音频后到」。
    本机资产检查（有没有参考音频）是**当场**做的：缺了就直接说失败。
    合成好了**不会自动播放**（主人点语音条才放）。
    """
    text = str(args.get("text") or "").strip()
    if not text:
        return _fail("要念的话不能为空。")
    from app.modules.voice.service import voice_service_enabled
    if not voice_service_enabled():
        return _fail("语音服务已关闭，请先在声音页启用")
    cfg = _cfg()
    from app.modules.voice.service import voice_character
    character = voice_character()
    if character.tts_engine in ("xiaomi", "openai", "minimax"):
        return _handle_api_speak(args, cfg, character, text)
    url = str(cfg.get("tts_url") or "http://127.0.0.1:9880")

    ref, prompt, emo_name, note = _resolve_ref(cfg, args.get("emotion"))
    if ref is None:
        return _fail("音色不在本地：%s 下没有可用的参考音频（本工具不会下载任何模型）。"
                     % _abs(cfg.get("voice_dir") or "voice/大肥鱼"))

    speed = args.get("speed")
    try:
        speed = float(speed) if speed is not None else 1.0
    except (TypeError, ValueError):
        speed = 1.0
    speed = max(0.5, min(2.0, speed))

    payload = {
        "text": text,
        "text_lang": "zh",
        "ref_audio_path": str(ref),
        "prompt_text": prompt,
        "prompt_lang": "zh",
        "media_type": "wav",
        "streaming_mode": False,
        "text_split_method": "cut5",
        "speed_factor": speed,
    }
    job_id = _job_id("speak")
    out = _out_dir(cfg) / ("%s.wav" % job_id)
    _start_job(cfg, "speak", "mcp_voice_speak",
               lambda: _speak_worker(cfg, url, payload, out, text),
               job_id=job_id, text=text, note=note, retry_args=args)
    extra = ""
    if emo_name:
        extra = "音色：%s。" % EMOTION_LABELS.get(emo_name, emo_name)
    if note:
        extra = (extra + "（%s）" % note).strip()
    return _accepted(job_id, "已经受理：正在合成这段语音（要几秒钟）。",
                     hint="「念啦」/「这就念给你听」/「马上念，等我几秒~」，"
                          "挑一个或者自己写", extra=extra)


# ---------------------------------------------------------------------------
# 翻唱（cover）：找歌 → 下载 → 分离人声 → RVC 音转音 → 混伴奏 → 播放
# ---------------------------------------------------------------------------
#
# 这是 qq-bridge 的 local_fetch_audio + local_voice_convert 的本机版：
# 找歌：先走**项目自己的 web_search 后端**（Tavily / DuckDuckGo），
#      找不到音频直链再退到免 key 的公开音源（网易云）；
# 下载 + 人声分离：用项目内的 scripts/rvc/rvc_fetch.py（rvc.fetch_script），
#      产物落进本地语音库 <voice_lib>/incoming/；
# 音转音：复用本机 RVC 的 infer.cli，把干声换成「大肥鱼」的嗓子；
# 混伴奏：ffmpeg 把原伴奏混回人声（mix=auto/on/off）。
#
# 三条硬规矩（跟文件头的铁律一样）：
#   · **绝不下载模型**：分离模型 / 音色权重必须本地已有，缺了就报错。
#     （rvc_fetch.py 里的 pymss 在模型缺失时会**自动下载**，所以这里
#      **先检查再调用**，绝不把 "--separate" 交给一台没有模型的机器。）
#   · **找不到歌就说找不到**：绝不拿自己编的词冒充那首歌。
#   · **哪一步失败说哪一步**：下载 / 分离 / 音转音 / 混音分开报。

#: 音频直链的扩展名（用来把「播放页」和「音频直链」分开）
_AUDIO_EXT_RE = re.compile(r"\.(mp3|m4a|flac|wav|aac|ogg|opus)(?:$|\?)", re.I)

#: 找歌 / 下载用的 UA（音源 CDN 认这个）
_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")

#: 网易云公开搜索 / 取直链的地址（免 key）
_NETEASE_SEARCH = "https://music.163.com/api/search/get/web?csrf_token="
_NETEASE_OUTER = "https://music.163.com/song/media/outer/url?id=%d.mp3"


def _norm_text(s: str) -> str:
    """去掉空白和标点，保留歌名中的版本信息。"""
    return re.sub(r"[\s\W_]+", "", str(s or ''), flags=re.UNICODE).lower()


def _safe_stem(text: str, limit: int = 24) -> str:
    """歌名 → 文件名安全片段（保留中文和字母数字）。"""
    s = re.sub(r"[^\w\u4e00-\u9fff-]+", "_", str(text or "").strip(), flags=re.UNICODE)
    return (s.strip("_") or "song")[:limit]


def _is_direct_audio(url: str) -> bool:
    """这个 URL 看起来是不是**音频直链**（而不是播放页）。"""
    return bool(_AUDIO_EXT_RE.search(str(url or "").split("#", 1)[0]))


def _http_text(url: str, data: Optional[bytes] = None,
               headers: Optional[dict] = None, timeout: float = 20.0) -> str:
    """发一个 HTTP 请求并返回文本（失败抛异常，调用方自己接）。"""
    req = urllib.request.Request(url, data=data, headers=headers or {})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", "replace")


_AUDIO_SEARCH = ContextVar('audio_search', default=None)
_NETEASE_NOTES = ContextVar('netease_notes', default=())


@contextmanager
def _audio_search_scope(exclude=()):
    current = _AUDIO_SEARCH.get()
    if current is not None:
        current['seen'].update(exclude)
        yield current
        return
    token = _AUDIO_SEARCH.set({'deadline': time.monotonic() + 90.0,
                               'seen': set(exclude), 'probes': 0})
    try:
        yield _AUDIO_SEARCH.get()
    finally:
        _AUDIO_SEARCH.reset(token)


def _audio_timeout(cap=8.0):
    _check_cancelled()
    state = _AUDIO_SEARCH.get()
    remaining = state['deadline'] - time.monotonic() if state else cap
    if remaining <= 0:
        raise TimeoutError('找音源已达到时间上限')
    return min(cap, remaining)


def _probe_audio(url: str, timeout: float = 8.0) -> Optional[dict]:
    try:
        return probe_audio(url, timeout=_audio_timeout(timeout), check=_check_cancelled)
    except (OSError, ValueError, RuntimeError) as e:
        log.debug('音源验证失败 %s：%s', url, e)
        return None


def _tavily_key() -> str:
    """项目自己的搜索后端（Tavily）用的 key —— 只取用，**不打印**。

    优先 config.yaml 的 brain.tavily_api_key，其次环境变量 TAVILY_API_KEY。
    """
    try:
        from app.core.configuration.config import load_config
        cfg = load_config()
        key = getattr(getattr(cfg, "brain", None), "tavily_api_key", "") or ""
        if key:
            return str(key)
    except Exception as e:  # noqa: BLE001
        log.debug("读 Tavily key 失败：%s", e)
    return str(os.environ.get("TAVILY_API_KEY") or "")


def _search_backend_text() -> str:
    """搜索后端**真实**的可用性（早先这里是写死的一句话，跟事实无关）。

    两件事分开说：Tavily 有没有 key（有没有网都快）、DuckDuckGo 的 ddgs
    包装没装（importlib 查，不导入、不联网、不装东西）。
    """
    parts = []
    if _tavily_key():
        parts.append("Tavily（已配置 key）")
    else:
        parts.append("Tavily（没配 key，用不了）")
    try:
        import importlib.util
        has_ddgs = importlib.util.find_spec("ddgs") is not None
    except Exception:  # noqa: BLE001
        has_ddgs = False
    parts.append("DuckDuckGo（ddgs 已装）" if has_ddgs
                 else "DuckDuckGo（没装 ddgs，用不了）")
    if not _tavily_key() and not has_ddgs:
        parts.append("两个都用不了 → 找歌只能靠直链和公开音源")
    else:
        parts.append("找歌会按顺序试这两个")
    return "；".join(parts)


def _project_web_search(query: str, limit: int = 8,
                        backend: str = "") -> tuple:
    """用**项目自己的** web_search 后端（Tavily / DuckDuckGo）搜。

    返回 (结果列表, 用的后端, 过程说明 problems)。
    两个后端都不可用时返回 ([], "", 为什么) —— **如实说搜不了**，绝不假装搜过。

    backend：'' = 先 Tavily 再 DuckDuckGo；'tavily' / 'ddg' = 只走那一个。
    为什么要能单点某个后端：Tavily 常常**搜到一堆网页但一条音频直链都没有**，
    那时还得再问一次 DuckDuckGo（两个后端的索引差很多），
    早先这里有结果就直接 return，DuckDuckGo 永远轮不到。
    """
    problems: list = []
    try:
        from app.agents.tools import _search as s
    except Exception as e:  # noqa: BLE001
        return [], "", ["本机没装项目的搜索后端（%s）"
                        % (str(e) or type(e).__name__)]

    def _tavily() -> Optional[list]:
        key = _tavily_key()
        if not key:
            problems.append("没配 Tavily key")
            return None
        try:
            res = s._tavily_search(query, limit, key, _audio_timeout(10.0), days=None)
        except JobCancelled:
            raise
        except Exception as e:  # noqa: BLE001
            problems.append("Tavily 失败（%s）" % (str(e) or type(e).__name__))
            return None
        if res:
            return list(res)
        problems.append("Tavily 没搜到结果")
        return None

    def _ddg() -> Optional[list]:
        try:
            res = s._ddg_search(query, limit, _audio_timeout(10.0))
        except JobCancelled:
            raise
        except Exception as e:  # noqa: BLE001
            problems.append("DuckDuckGo 不可用（%s）" % (str(e) or type(e).__name__))
            return None
        if res:
            return list(res)
        problems.append("DuckDuckGo 没搜到结果")
        return None

    want = str(backend or "").strip().lower()
    order = [("Tavily", _tavily), ("DuckDuckGo", _ddg)]
    if want == "tavily":
        order = order[:1]
    elif want in ("ddg", "duckduckgo"):
        order = order[1:]
    for name, fn in order:
        res = fn()
        if res:
            return res, name, problems
    return [], "", problems


def _direct_from_results(res: list, want: str, backend: str,
                         notes: list, query: str, artist: str = ''):
    state = _AUDIO_SEARCH.get()
    cands = []
    for r in res:
        url = http_url(r.get('url') or '')
        title = _norm_text(r.get('title') or '')
        content = _norm_text(r.get('content') or '')
        if not url or (want and want not in title and want not in _norm_text(url)):
            continue
        if artist and artist not in title + content:
            continue
        if any(version in title and version not in want for version in (
                '架子鼓', '伴奏', '纯音乐', 'remix', 'live', 'dj版', '翻唱版',
                '铃声', '加速版', '降调版', '升调版')):
            continue
        host = urllib.parse.urlsplit(url).hostname or ''
        if any(host == h or host.endswith('.' + h) for h in (
                'pan.quark.cn', 'pan.baidu.com', 'aliyundrive.com', 'alipan.com')):
            continue
        score = (2 if _is_direct_audio(url) else 0) + (2 if want in title else 0)
        cands.append((score, url))
    cands.sort(key=lambda x: -x[0])
    for _score, url in cands[:4]:
        _audio_timeout()
        if state and (url in state['seen'] or state['probes'] >= 6):
            continue
        if state is not None:
            state['seen'].add(url)
            state['probes'] += 1
        probe = _probe_audio(url)
        if probe:
            notes.append('已验证音源：%s' % url[:120])
            # 保留播放页，下载子进程据此重新解析短效链接并携带 Referer。
            return url
    if res:
        notes.append('「%s」→ %s 返回 %d 条，没有音频直链或可用播放页'
                     % (query, backend, len(res)))
    return None


def _search_direct_links(song: str, artist: str = '') -> tuple:
    with _audio_search_scope():
        return _search_direct_links_impl(song, artist)


def _search_direct_links_impl(song: str, artist: str) -> tuple:
    notes = []
    ddg_unavailable = False
    want = _norm_text(song)
    base = ('%s %s' % (song, artist)).strip()
    queries = [base + ' 音频 在线播放', base + ' mp3']
    for q in queries:
        try:
            _audio_timeout()
            res, backend, problems = _project_web_search(q, 8)
            if problems:
                notes.append('「%s」→ %s' % (q, '；'.join(problems)))
            url = _direct_from_results(res, want, backend, notes, q, _norm_text(artist))
            if url:
                return url, backend, notes
            if backend and backend != 'DuckDuckGo' and not ddg_unavailable:
                _audio_timeout()
                res2, backend2, problems2 = _project_web_search(q, 8, backend='ddg')
                notes.extend(problems2)
                ddg_unavailable = not backend2
                url = _direct_from_results(res2, want, backend2, notes, q, _norm_text(artist))
                if url:
                    return url, backend2, notes
        except TimeoutError:
            notes.append('找音源已达到时间上限')
            break
    return None, '', notes or ['搜索后端没有可用结果']


def _netease_candidates(song: str, artist: str = "", limit: int = 8) -> list:
    """网易云公开搜索：找同名歌。返回原始 song 列表。"""
    q = ("%s %s" % (song, artist)).strip()
    body = urllib.parse.urlencode(
        {"s": q, "type": "1", "offset": "0", "total": "true", "limit": str(limit)}
    ).encode("utf-8")
    text = _http_text(_NETEASE_SEARCH, data=body,
                       headers={"User-Agent": _UA, "Referer": "https://music.163.com/"},
                       timeout=_audio_timeout(10.0))
    obj = json.loads(text)
    return (obj.get("result") or {}).get("songs") or []


def _netease_pick(song: str, artist: str = "") -> Optional[dict]:
    reasons = []
    try:
        return _netease_pick_impl(song, artist, reasons)
    finally:
        _NETEASE_NOTES.set(tuple(reasons))


def _netease_pick_impl(song: str, artist: str, reasons: list) -> Optional[dict]:
    """_netease_pick 的干活的版本：每个落选的候选都往 reasons 里写一句话。"""
    want = _norm_text(song)
    want_artist = _norm_text(artist)
    picks = []
    candidates = _netease_candidates(song, artist)
    if not candidates:
        reasons.append("搜不到任何结果")
    for s in candidates:
        name = str(s.get("name") or "")
        artists = "/".join(str(a.get("name") or "") for a in (s.get("artists") or []))
        n = _norm_text(name)
        if not n or not want:
            continue
        if n == want:
            score = 4
        else:
            continue
        if want_artist:
            if want_artist not in [_norm_text(a.get('name') or '') for a in (s.get('artists') or [])]:
                continue
            score += 2
        # fee=1 是 VIP：网易云不给下载直链（会跳 404），跳过
        try:
            fee = int(s.get("fee") or 0)
        except (TypeError, ValueError):
            fee = 0
        if fee in (1, 4):
            if len(reasons) < 3:
                reasons.append("《%s》-%s 是 VIP（fee=1）" % (name, artists))
            continue
        if s.get('id'):
            picks.append((score, {"id": s['id'], "name": name, "artists": artists}))
    if not picks:
        if not reasons:
            reasons.append("没有歌名和歌手匹配的可用歌曲（搜到 %d 首）" % len(candidates))
        return None
    picks.sort(key=lambda p: -p[0])
    best = dict(picks[0][1])
    best['alternatives'] = [p[1] for p in picks[1:3]]
    return best


def _netease_direct_url(song_id: int) -> Optional[str]:
    url = _NETEASE_OUTER % int(song_id)
    result = _probe_audio(url)
    return result.get('url', url) if result else None



def _find_audio_url(song: str, artist: str = '', *, exclude=()) -> tuple:
    with _audio_search_scope(exclude):
        return _find_audio_url_impl(song, artist)


def _find_audio_url_impl(song: str, artist: str) -> tuple:
    notes = []
    url, backend, n = _search_direct_links(song, artist)
    notes.extend(n)
    if url:
        return url, '搜索后端（%s）验证的音源' % backend, '；'.join(notes)
    _NETEASE_NOTES.set(())
    try:
        _audio_timeout()
        pick = _netease_pick(song, artist)
        if pick:
            seen_ids = set()
            for candidate in [pick] + pick.get('alternatives', []):
                _audio_timeout()
                sid = candidate['id']
                outer = _NETEASE_OUTER % int(sid)
                state = _AUDIO_SEARCH.get()
                if sid in seen_ids or outer in state['seen']:
                    continue
                seen_ids.add(sid)
                state['seen'].add(outer)
                direct = _netease_direct_url(sid)
                if direct and (direct == outer or direct not in state['seen']):
                    source = '网易云公开音源（《%s》-%s）' % (candidate['name'], candidate['artists'])
                    return direct, source, '；'.join(notes)
                notes.append('网易云《%s》-%s：链接不可用或受访问限制'
                             % (candidate['name'], candidate['artists']))
        else:
            notes.append('网易云没挑到能下载的《%s》（%s）'
                         % (song, '；'.join(_NETEASE_NOTES.get()) or '没有同名歌'))
    except JobCancelled:
        raise
    except Exception as exc:
        notes.append('网易云搜索失败（%s）' % exc)
    return None, '', '；'.join(notes)


def _num(value, default: float = 0.0) -> float:
    """把参数里的数字取出来（取不到就用默认值）。"""
    if value is None:
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _fetch_script_path(cfg: dict) -> Path:
    """下载 + 人声分离脚本（配置 rvc.fetch_script，项目内的 scripts/rvc/rvc_fetch.py）。"""
    return _abs(_rvc_cfg(cfg).get("fetch_script") or "")


def _separate_model(cfg: dict) -> tuple:
    """本机已有的**人声分离模型**。

    返回 (模型路径 or None, pymss 模型根目录 or None)。
    找不到就返回 (None, None) —— 调用方必须报错，**绝不下载**。

    查找的地方跟 tools/pymss/model_registry.py 一致：
    PYMSS_MODEL_DIR → <RVC 根>/all_models → ~/.cache/pymss/models，
    目录里再按分类名（experimental_general）放的那一份也认。
    """
    name = str(_rvc_cfg(cfg).get("separate_model")
               or "bs_roformer_anvuew_sdr_12.45.ckpt")
    roots = []
    # **项目里的** models/rvc/pymss_weights（模型已经搬进项目了）
    roots.append(_abs("models/rvc/pymss_weights"))
    env = os.environ.get("PYMSS_MODEL_DIR")
    if env:
        roots.append(Path(env))
    rvc_root = _rvc_root(cfg)
    if rvc_root.is_dir():
        roots.append(rvc_root / "all_models")
    roots.append(Path.home() / ".cache" / "pymss" / "models")
    for root in roots:
        for cand in (root / name, root / "experimental_general" / name):
            if cand.is_file():
                return cand, root
    return None, None


def _voice_lib_path(cfg: dict) -> Path:
    """翻唱用的本地语音库目录（**只算路径，不建目录**）。

    盘点状态用这个 —— 面板是只读的，不该顺手在磁盘上建目录。
    """
    lib = str(_rvc_cfg(cfg).get("voice_lib") or "")
    return _abs(lib) if lib else (_out_dir(cfg) / "voice_lib")


def _voice_lib_dir(cfg: dict) -> Path:
    """翻唱用的本地语音库目录（rvc_fetch.py 往这儿放下载+分离好的音频）。"""
    d = _voice_lib_path(cfg)
    try:
        d.mkdir(parents=True, exist_ok=True)
    except OSError as e:  # noqa: BLE001
        log.warning("建语音库目录失败 %s：%s", d, e)
    return d


#: 本进程内是否撞过 CUDA 显存不足（撞过一次就一律回落 CPU，别让主人反复等 OOM）。
_CUDA_OOM_SEEN = False


def _looks_cuda_oom(text: str) -> bool:
    """这段输出像不像「显存不够」。"""
    low = str(text or "").lower()
    return ("cuda out of memory" in low or "outofmemoryerror" in low
            or ("cuda" in low and "out of memory" in low))


def _mark_cuda_oom() -> None:
    global _CUDA_OOM_SEEN
    if not _CUDA_OOM_SEEN:
        _CUDA_OOM_SEEN = True
        log.warning("GPU 显存不足：本进程内后续一律回落 CPU（分离与音转音都是）")


def _torch_device(cfg: dict) -> str:
    """配置里的 rvc.device（cpu / cuda）→ 脚本要的 torch 设备名。

    **显存是硬约束**：8GB 卡上 GPT-SoVITS 常驻占 ~7GB（实测 free 只剩 992MB）。
    实测这条余量下 fp16 推理与分离都能跑通（音转音 31 秒、分离 12 秒），
    所以默认给 cuda；一旦真的撞 OOM，本进程内粘性回落 CPU，不再反复试。
    """
    if _CUDA_OOM_SEEN:
        return "cpu"
    dev = str(_rvc_cfg(cfg).get("device") or "cuda").strip().lower()
    return "cuda" if dev in ("cuda", "gpu", "nvidia", "auto") else "cpu"


def _ffmpeg_path(cfg: dict) -> str:
    """ffmpeg 可执行文件（混伴奏用）。配置里没配就找 PATH 上的。"""
    raw = str(_rvc_cfg(cfg).get("ffmpeg") or "").strip()
    if raw:
        p = Path(raw)
        if p.is_file():
            return str(p)
    return shutil.which("ffmpeg") or "ffmpeg"


#: rvc_fetch.py 的下载进度行（「下载中 已 3.2 MB（210 KB/s）」）。
_DOWNLOAD_PROGRESS_RE = re.compile(r"下载中\s*已\s*([0-9]+(?:\.[0-9]+)?)\s*MB")


def _fetch_stage(stdout: str) -> str:
    """从 rvc_fetch.py 自己的打印判断它卡在哪一步（好如实说哪一步失败）。"""
    if "已下载" not in stdout:
        return "下载"
    if "已转码" not in stdout:
        return "转码"
    if "分离产物" not in stdout:
        return "人声分离"
    return "落盘"


def _download_failed_text(stage: str, detail: str, rvc: dict) -> str:
    """下载这一步失败 → 一句看得懂的话。

    必须说清**是下载卡住**（不是桌宠卡死、也不是人声分离失败），并给出可调
    参数名 —— 老文案只有「下载失败：…」，主人分不清是网络卡、进程死，还是
    分离模型坏了，也不知道该改哪个值。
    """
    d = str(detail or "").strip()
    if stage != "下载":
        return d
    stall = _num((rvc or {}).get("download_stall_s"), 30.0)
    total = _num((rvc or {}).get("download_timeout_s"), 300.0)
    status_match = re.search(r'\bHTTP\s+([1-5]\d{2})\b', d, re.IGNORECASE)
    status = int(status_match.group(1)) if status_match else None
    if status == 429:
        return "%s。音源请求过于频繁，请稍后重试或换一个音源。" % d.rstrip("。")
    if status is not None and status >= 500:
        return ("%s。下载时音源服务器或中间网关暂时不可用，"
                "请稍后重试或换一个音源。" % d.rstrip("。"))
    # 分清两类失败：**音源拒绝**（403/404/失效链接）不是「卡住」，给调参提示没用；
    # 只有停滞/超时才是「下载卡住」。混着说会把主人引到错误的排查方向。
    if "HTTP" in d or "403" in d or "404" in d or "拒绝" in d:
        return ("%s。这一步是**下载**被音源拒绝 —— 与桌宠、人声分离都无关；"
                "常见原因是这个直链过期（带时间戳/token 的链接）或被防盗链拦了。"
                "让她重新搜一次换条链接，通常就好了。" % d.rstrip("。"))
    tail = ("这一步是**下载**卡住 —— 不是桌宠卡死，也不是人声分离失败。"
            "可调：rvc.download_stall_s（现在 %d 秒收不到数据就放弃）、"
            "rvc.download_timeout_s（现在 %d 秒的总时长上限）；"
            "换个音源链接重试通常就好了。" % (int(stall), int(total)))
    return ("%s。%s" % (d.rstrip("。"), tail)) if d else tail


def _fetch_death_text(code: int, out: str, err: str, part_files=None) -> str:
    """下载脚本没给出结果就结束了 —— 分清「被终止」和「自己没输出」。

    为什么不能只说「（脚本没有输出）」：用户实测手动 taskkill 掉卡住的
    rvc_fetch 进程树后，任务终态写着「下载失败：（脚本没有输出）」—— 那句话
    既没说是被谁结束的，也容易被读成「脚本正常运行但一声不吭」。
    rvc_fetch.py 自己出错时**一定会**先打一行 {"ok": false} 再退 1，
    所以「非 0 返回码 + 一个字节都没说」只可能是它没跑到打印就被结束了；
    半路留下的 .part 是更硬的线索（说明它死在下载途中）。
    """
    parts = [str(x) for x in (part_files or []) if x]
    if parts:
        return ("下载进程被终止（可能是被手动结束，或被外面的看门狗/杀软杀掉）："
                "它半路留下了半成品 %s。这次不会有产物，重试或换条链接就好。"
                % os.path.basename(parts[0]))
    said = (out or "").strip() or (err or "").strip()
    tail = [x for x in said.splitlines() if x.strip()][-1][:300] if said else ""
    if code is not None and int(code) < 0:
        return ("下载进程被信号终止（返回码 %d），不是脚本自己报的错；"
                "这次不会有产物。" % int(code))
    if int(code or 0) == 0:
        return ("下载脚本正常退出（返回码 0），但没给出结果、也没说自己失败：%s"
                % (tail or "（它一个字节都没说）"))
    if not said:
        return ("下载进程被终止（可能是被手动结束 / 被杀软拦截 / 解释器没起来）："
                "返回码 %d、一个字节输出都没有。rvc_fetch.py 自己出错时会先打一行"
                ' {"ok": false} 再退 1，所以「非 0 返回码 + 零输出」只可能是它没跑到'
                "打印就被结束了。这次不会有产物，重试或换条链接。" % int(code))
    return "下载进程异常退出（返回码 %d）：%s" % (int(code), tail)


def _fetch_leftovers(cfg: dict, lib_dir: Path, since: float) -> list:
    """这次下载可能留下的半成品（*.part）—— 用来判断它是**被终止**的。"""
    import tempfile
    dirs = []
    root = _rvc_root(cfg)
    if str(root or ""):
        dirs.append(Path(root) / "logs" / "fetch")
    dirs.append(Path(tempfile.gettempdir()) / "pet_rvc_fetch")
    dirs.append(Path(lib_dir) / "incoming")
    found = []
    for d in dirs:
        try:
            for f in Path(d).glob("*.part"):
                try:
                    if not since or f.stat().st_mtime >= since - 5.0:
                        found.append(str(f))
                except OSError:
                    continue
        except OSError:
            continue
    return found


def _run_fetch(cfg: dict, url: str, lib_dir: Path, start: float = 0.0,
               end: float = 0.0, sep_model: Optional[Path] = None,
               sep_model_dir: Optional[Path] = None) -> dict:
    """调 rvc_fetch.py 下载（+ 可选分离人声）。

    返回 {"ok": bool, "payload": {...}, "stage": 阶段, "error": 原因}。
    """
    rvc = _rvc_cfg(cfg)
    py_path = _rvc_python(cfg)
    script = _fetch_script_path(cfg)
    rvc_root = _rvc_root(cfg)
    cmd = [str(py_path), str(script), "--url", url, "--lib-dir", str(lib_dir)]
    if start > 0:
        cmd += ["--start", str(start)]
    if end > 0:
        cmd += ["--end", str(end)]
    if sep_model is not None:
        cmd += ["--separate", "--model", sep_model.name]
    # 脚本里**不再写死**任何本机路径 / 设备：全从配置注入。
    # （写死 E:\AI\RVC 和 E:\Pythonfmpeg.exe 的脚本换台机器就废，
    #  写死 --device cuda 的脚本在 CPU 模式下会去碰不存在的 CUDA。）
    if rvc_root.is_dir():
        cmd += ["--rvc-root", str(rvc_root)]
    ffmpeg = _ffmpeg_path(cfg)
    if ffmpeg:
        cmd += ["--ffmpeg", str(ffmpeg)]
    cmd += ["--device", _torch_device(cfg)]
    # 下载的两个自保上限（脚本自己判停滞/超时，父进程只负责注入）：
    # 少了它们，一次「服务器慢慢吐字节」就能挂满 1800 秒墙钟。
    cmd += ["--stall-seconds", str(int(_num(rvc.get("download_stall_s"), 30.0))),
            "--download-timeout",
            str(int(_num(rvc.get("download_timeout_s"), 300.0)))]
    env = _rvc_env(cfg)
    if sep_model_dir is not None:
        # 告诉 pymss 模型在哪儿 —— 免得它以为自己没模型就去下载
        env["PYMSS_MODEL_DIR"] = str(sep_model_dir)
    timeout = float(rvc.get("fetch_timeout_s") or 1800)
    # 下载/分离是**网络 I/O**：默认 fetch_watchdog_s=0（看门狗关掉），
    # 靠上面这个墙钟兜底。主人真要它判卡死才打开。
    guard = _stage_watchdog_s(rvc, "fetch")
    # 一条进程干好几段（下载 → 转码 → 分离），阶段要边跑边更新：
    # 判死时主人得知道卡在哪一段，而不是笼统的「下载失败」。
    stage_box = {"name": "下载"}

    def _on_line(line: str) -> None:
        """rvc_fetch.py 自己的打印 → 任务阶段（界面上看得出卡在哪一步）。

        「下载中 已 X MB」要**原样**翻进 stage：心跳只证明 worker 线程还活着
        （用户实测：心跳一直正常，下载却 16 分钟没进一个字节），字节数才是
        真进展，看门狗和人都得看它。
        """
        m = _DOWNLOAD_PROGRESS_RE.search(line)
        if m:
            stage_box["name"] = "下载"
            report_stage("下载中 已 %s MB" % m.group(1))
        elif "下载开始" in line:
            stage_box["name"] = "下载"
            report_stage("下载中")
        elif "已下载" in line:
            stage_box["name"] = "转码"
            report_stage("转码中")
        elif "已转码" in line:
            stage_box["name"] = "人声分离" if sep_model is not None else "收尾"
            report_stage("分离中" if sep_model is not None else "收尾中")
        elif "分离产物" in line:
            stage_box["name"] = "收尾"
            report_stage("收尾中")

    t0 = time.time()

    def _spawn():
        return _run_proc(
            cmd, cwd=str(rvc_root) if rvc_root.is_dir() else None,
            timeout=timeout, env=env, startup_watchdog_s=guard,
            label="下载脚本（rvc_fetch.py）", on_line=_on_line,
            stage=lambda: stage_box["name"],
            config_key=_stage_watchdog_key("fetch"))

    try:
        code, out, err = _spawn()
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "payload": {}, "stage": "下载+分离",
                "error": "跑不动下载脚本（%s）" % (str(e) or type(e).__name__)}
    if code == PROC_STARTUP_STUCK:
        # 启动即冻结是**间歇性环境问题**（杀软/加载器），实测同一命令换一次就能跑通
        # （我这边同 URL 同参数 4 秒下完 5MB）。所以自动重试一次，别让主人白等。
        log.warning("下载脚本启动即冻结，自动重试一次")
        report_stage("重试中（上一次启动即卡住）")
        try:
            code, out, err = _spawn()
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "payload": {}, "stage": "下载+分离",
                    "error": "跑不动下载脚本（重试也失败：%s）" % (str(e) or type(e).__name__)}
    if code == PROC_STARTUP_STUCK:
        # 重试还是冻结 —— 这句就是主人要看的结论
        return {"ok": False, "payload": {}, "stage": "下载+分离",
                "error": _proc_reason(err) + "（已自动重试一次，仍然卡在启动上）"}
    if code == PROC_TIMEOUT:
        stage = _fetch_stage(out)
        return {"ok": False, "payload": {}, "stage": stage,
                "error": _download_failed_text(
                    stage,
                    "超过 %d 秒还没结束，已放弃（整棵进程树都杀掉了）。可调："
                    "rvc.fetch_timeout_s。" % int(timeout), rvc)}
    blob = out + "\n" + (err or "")
    payload = None
    for line in reversed([x.strip() for x in out.splitlines() if x.strip()]):
        if line.startswith("{"):
            try:
                payload = json.loads(line)
                break
            except json.JSONDecodeError:
                continue
    if payload and payload.get("ok"):
        return {"ok": True, "payload": payload, "stage": "", "error": ""}
    stage = _fetch_stage(out)
    if payload and payload.get("error"):
        # 脚本自己说了失败原因（最准）—— 下载阶段的再补一句「是下载卡住」。
        detail = _download_failed_text(stage, str(payload["error"]), rvc)
    elif code == 0:
        detail = _fetch_death_text(code, out, err or "")
    else:
        # 没 payload、返回码也不是 0：分清「被终止」和「正常运行但没输出」。
        # 半路上的 .part 是硬线索（只认这次跑起来之后产生的）。
        detail = _fetch_death_text(code, out, err or "",
                                   _fetch_leftovers(cfg, lib_dir, t0))
    return {"ok": False, "payload": {}, "stage": stage, "error": detail}


def _run_rvc(cfg: dict, src: Path, out: Path, pitch: int = 0) -> tuple:
    """跑一次 RVC 音转音（infer.cli）。

    src 可以是单个文件，也可以是一个**目录**（目录模式 = 一次模型加载跑多块）。
    返回 (成功?, 失败原因)。
    """
    rvc = _rvc_cfg(cfg)
    py_path = _rvc_python(cfg)
    rvc_root = _rvc_root(cfg)
    weight = _rvc_weight_path(cfg)
    index_rate = _num(rvc.get("index_rate"), 0.75)
    timeout = float(rvc.get("convert_timeout_s") or 900)
    env = _rvc_env(cfg)

    def _run(rate: float):
        cmd = [str(py_path), "-m", "infer.cli",
               "--model", str(weight),
               "--input", str(src),
               "--output", str(out),
               "--f0-method", str(rvc.get("f0_method") or "rmvpe"),
               "--protect", str(rvc.get("protect") or 0.33),
               "--index-rate", str(rate),
               "--overwrite"]
        if pitch:
            cmd += ["--pitch", str(pitch)]
        return _run_proc(
            cmd, cwd=str(rvc_root) if rvc_root.is_dir() else None,
            timeout=timeout, env=env,
            startup_watchdog_s=_stage_watchdog_s(rvc, "convert"),
            label="RVC 推理进程", stage="音转音",
            config_key=_stage_watchdog_key("convert"))

    try:
        code, sout, serr = _run(index_rate)
    except Exception as e:  # noqa: BLE001
        return False, "跑不动 RVC 脚本（%s）" % (str(e) or type(e).__name__)
    if code == PROC_STARTUP_STUCK:
        # 起来了但一步都不走（加载器/杀软拦住）—— 不是「慢」，别等 900 秒
        return False, _proc_reason(serr)
    if code == PROC_TIMEOUT:
        return False, ("RVC 推理超过 %d 秒还没结束，已放弃（整棵进程树都杀掉了）"
                       % int(timeout))
    blob = (serr or "") + "\n" + (sout or "")
    if code != 0 and _looks_cuda_oom(blob) and not _CUDA_OOM_SEEN:
        # 显存真不够：粘性回落 CPU 后立刻重试一次（此时 _rvc_env 已经把显卡藏起来）
        _mark_cuda_oom()
        log.warning("音转音 CUDA 显存不足，改走 CPU 重试一次")
        return _run_rvc(cfg, src, out, pitch)
    if code != 0 or not (out.is_file() or out.is_dir()):
        # 索引缺失只是「检索增强」没了 —— 退化成无索引再跑一次
        if index_rate > 0 and ("index" in blob.lower() or "索引" in blob):
            try:
                code, sout, serr = _run(0)
                blob = (serr or "") + "\n" + (sout or "")
            except Exception as e:  # noqa: BLE001
                return False, ("无索引重跑也失败（%s）"
                               % (str(e) or type(e).__name__))
        else:
            tail = [x for x in blob.splitlines() if x.strip()]
            detail = tail[-1][:300] if tail else "（没有输出）"
            return False, "RVC 返回码 %s，最后一行：%s" % (code, detail)
    if out.is_file() and out.stat().st_size <= 0:
        tail = [x for x in blob.splitlines() if x.strip()]
        detail = tail[-1][:300] if tail else "（没有输出）"
        return False, "RVC 没有产出音频（%s）" % detail
    return True, ""


def _run_convert(cfg: dict, src: Path, out: Path, pitch: int = 0) -> tuple:
    """RVC 音转音：把干声换成「大肥鱼」的嗓子。

    长音频**分块**跑（一次模型加载 + N 块，最后拼起来）：
    整段一次喂进去显存吃太狠，本机 GPU 一满就慢到没法用
    （本机实测 180 秒：整段 >8 分钟，分成 6 块只要 39 秒）。

    返回 (成功?, 失败原因)。
    """
    chunk_s = _num(_rvc_cfg(cfg).get("convert_chunk_s"), 30.0)
    src_dur = _wav_info(src)[1]
    if chunk_s <= 0 or src_dur <= chunk_s * 1.2:
        return _run_rvc(cfg, src, out, pitch)

    work = out.parent / (out.stem + "_chunks")
    out_dir = out.parent / (out.stem + "_chunks_out")
    for d in (work, out_dir):
        try:
            d.mkdir(parents=True, exist_ok=True)
        except OSError as e:  # noqa: BLE001
            return False, "建分块目录失败 %s（%s）" % (d, e)
    # 切块
    split = subprocess.run(
        [_ffmpeg_path(cfg), "-y", "-v", "error", "-i", str(src),
         "-f", "segment", "-segment_time", str(chunk_s),
         "-c", "copy", str(work / "chunk_%03d.wav")],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=300)
    chunks = sorted(work.glob("chunk_*.wav"))
    if split.returncode != 0 or not chunks:
        return False, "切块失败（RVC 一次吃不下这么长的音频）"
    # 一次模型加载跑完所有块
    ok, err = _run_rvc(cfg, work, out_dir, pitch)
    if not ok:
        return False, err
    pieces = sorted(out_dir.glob("chunk_*.wav"))
    if len(pieces) != len(chunks):
        return False, "分块音转音只出了 %d/%d 块" % (len(pieces), len(chunks))
    # 拼回去
    listing = work / "concat.txt"
    try:
        listing.write_text("".join("file '%s'\n" % p.as_posix()
                                   for p in pieces), encoding="utf-8")
    except OSError as e:  # noqa: BLE001
        return False, "写拼接清单失败（%s）" % e
    merged = subprocess.run(
        [_ffmpeg_path(cfg), "-y", "-v", "error", "-f", "concat", "-safe", "0",
         "-i", str(listing), "-c", "copy", str(out)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=300)
    if merged.returncode != 0 or not out.is_file() or out.stat().st_size <= 0:
        tail = [x for x in (merged.stderr or "").splitlines() if x.strip()]
        return False, "拼接失败：%s" % (tail[-1][:200] if tail else "（没有输出）")
    # 分块用完就删 —— 别在产物目录里堆几十兆垃圾
    for d in (work, out_dir):
        shutil.rmtree(d, ignore_errors=True)
    return True, ""


def _mix_with_instrumental(cfg: dict, vocal: Path, instrumental: Path,
                            out: Path, volume: float = 0.75) -> tuple:
    """把原伴奏混回翻唱的人声里（ffmpeg）。

    返回 (成功?, 失败原因)。
    """
    cmd = [_ffmpeg_path(cfg), "-y", "-v", "error",
           "-i", str(vocal), "-i", str(instrumental),
           # 两路先统一到 48k（人声是 RVC 的 48k，伴奏是下载时的 44.1k）。
           # normalize=0 必须给：amix 默认会把和再除以 2，白白小一档。
           "-filter_complex",
           "[0:a]aresample=48000,volume=1.0[v];[1:a]aresample=48000,volume=%s[m];"
           "[v][m]amix=inputs=2:duration=longest:normalize=0[out]" % volume,
           "-map", "[out]", "-ac", "1", str(out)]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=300)
    except subprocess.TimeoutExpired:
        return False, "ffmpeg 混音超过 300 秒还没结束"
    except Exception as e:  # noqa: BLE001
        return False, "跑不动 ffmpeg（%s）" % (str(e) or type(e).__name__)
    if not out.is_file() or out.stat().st_size <= 0:
        tail = [x for x in (proc.stderr or "").splitlines() if x.strip()]
        return False, tail[-1][:200] if tail else "ffmpeg 没有产出文件"
    return True, ""


def _cover_worker(cfg: dict, args: dict, song: str, artist: str,
                   url: str, job_id: str) -> tuple:
    with _audio_search_scope():
        return _cover_worker_impl(cfg, args, song, artist, url, job_id)


def _cover_worker_impl(cfg: dict, args: dict, song: str, artist: str,
                        url: str, job_id: str) -> tuple:
    """后台跑整条翻唱链路。返回 (成功?, 信息)。

    找歌 → 下载 →（可选）分离人声 → RVC 音转音 →（可选）混伴奏 → 落盘。
    哪一步失败就**说哪一步**（信息里的 error）。
    """
    t0 = time.time()
    rvc = _rvc_cfg(cfg)
    report_stage("找音源中")
    _check_cancelled()
    # 自检放后台线程 —— 和 sing_worker 一样。
    # 实测：应用刚启动时 Defender 可能在扫新进程，RVC venv 的 python.exe
    # 冷启动被拖到 15+ 秒，阻塞 probe 会直接让整条翻唱链路卡住。
    # probe 只 import sys，真正合成时如果 RVC 解释器真坏了，sing_script /
    # _run_convert 会报更有用的错（DLL 缺失、torch 没装等）。
    _warm_rvc_check(cfg)

    if url:
        source = "调用方提供的音源"
    else:
        url, source, notes = _find_audio_url(song, artist)
        if not url:
            return False, {"error": (
                "没找到《%s》%s的音频直链%s。**不会**用自己编的词冒充这首歌唱 —— "
                "公开音源可能受会员、登录或站点访问限制。可以补充歌手名、提供可访问的播放页，"
                "或换一首歌；不要重复搜索相同的失效地址。"
                % (song, ("（%s）" % artist) if artist else "",
                   ("（%s）" % notes) if notes else ""))}

    # 下载 +（可选）分离人声
    lib_dir = _voice_lib_dir(cfg)
    start = _num(args.get("start"), 0.0)
    end = _num(args.get("end"), 0.0)
    trimmed = ""
    max_s = _num(rvc.get("cover_max_seconds"), 180.0)
    if end <= 0 and max_s > 0:
        # 整首太长会跑太久 —— 截一段，并且**如实告诉主人**截了。
        end = start + max_s
        trimmed = "（整首太长，这次只取了前 %d 秒）" % int(max_s)
    sep_model, sep_model_dir = _separate_model(cfg)
    separated = sep_model is not None
    sep_name = str(rvc.get("separate_model") or "bs_roformer_anvuew_sdr_12.45.ckpt")
    report_stage("下载中")
    fetched = _run_fetch(cfg, url, lib_dir, start, end,
                         sep_model if separated else None,
                         sep_model_dir if separated else None)
    if not fetched["ok"] and fetched['stage'] == '下载' and song:
        _check_cancelled()
        report_stage('当前音源不可用，查找其他音源')
        alternate, alt_source, _notes = _find_audio_url(song, artist, exclude=(url,))
        if alternate and alternate != url:
            source = alt_source
            report_stage('下载中（备用音源）')
            fetched = _run_fetch(cfg, alternate, lib_dir, start, end,
                                 sep_model if separated else None,
                                 sep_model_dir if separated else None)
    if not fetched["ok"]:
        return False, {"error": "%s失败：%s" % (fetched["stage"], fetched["error"])}
    payload = fetched["payload"]
    vocal = lib_dir / str(payload.get("name") or "")
    if not vocal.is_file():
        return False, {"error": "下载成功，但语音库里没有这个文件：%s" % vocal}
    instrumental = None
    if payload.get("instrumental"):
        cand = lib_dir / str(payload["instrumental"])
        if cand.is_file():
            instrumental = cand
    # 歌本来没那么长 → 不用提「截了一段」
    if trimmed:
        _vdur = _wav_info(vocal)[1]
        if _vdur and _vdur < max_s - 1.0:
            trimmed = ""

    # 音转音（换成「大肥鱼」的嗓子）
    out_dir = _out_dir(cfg)
    conv_out = out_dir / ("%s_vocal.wav" % job_id)
    try:
        pitch = int(args.get("pitch") or 0)
    except (TypeError, ValueError):
        pitch = 0
    report_stage("音转音中")
    ok, err = _run_convert(cfg, vocal, conv_out, pitch)
    if not ok:
        return False, {"error": "音转音失败：%s" % err}

    # 混伴奏（mix=auto/on/off）
    mix_mode = str(args.get("mix") or "auto").strip().lower()
    mix_volume = max(0.0, min(2.0, _num(args.get("mix_volume"),
                                          _num(rvc.get("mix_volume"), 0.75))))
    final = conv_out
    mixed = False
    notes_out = []
    if mix_mode == "off":
        notes_out.append("这次是清唱版（原伴奏被静音）。")
    elif instrumental is not None:
        mix_out = out_dir / ("%s.wav" % job_id)
        report_stage("混音中")
        ok, err = _mix_with_instrumental(cfg, conv_out, instrumental,
                                         mix_out, mix_volume)
        if ok:
            final = mix_out
            mixed = True
        else:
            notes_out.append("混伴奏失败（%s），这次给的是清唱版。" % err)
    elif mix_mode == "on":
        return False, {"error": "要求带伴奏，但这段素材没有伴奏轨"
                                "（没分离出伴奏），只能给清唱版。"}
    else:
        notes_out.append("这段素材没有伴奏轨，这次给的是清唱版。")
    if not separated:
        notes_out.append("本机没有 %s 人声分离模型，这次是整段音频直接换调，"
                         "伴奏也跟着变了调。" % sep_name)
    if trimmed:
        notes_out.append(trimmed)

    size, dur = _wav_info(final)
    if size <= 0:
        return False, {"error": "音转音没有产出音频文件。"}
    write_voice_meta(final, "sing", dur, size,
                     "%s%s" % (song, (" - " + artist) if artist else ""))
    kind = "大肥鱼的嗓子 + 原曲伴奏" if mixed else "只有大肥鱼的人声"
    note = " ".join(notes_out + ["这次是%s。" % kind,
                                 "音源：%s。这是对原曲的**翻唱**，不是原唱。"
                                 % source,
                                 "全程花了 %.1f 秒。" % (time.time() - t0)])
    return True, {"path": str(final), "duration": dur, "size": size,
                  "text": "%s%s" % (song, (" - " + artist) if artist else ""),
                  "note": note, "kind_text": kind}


def handle_cover(args: dict) -> dict:
    """voice_sing(song=...)：翻唱一首歌。

    **立刻返回** —— 整条链路（找歌 → 下载 → 分离 → 音转音 → 混伴奏）
    在后台线程里跑，主人不用等（等三分钟主人就走了）。
    本机资产检查是**当场**做的：缺了就直接说失败，不进后台。
    合成好了**不会自动播放**（点语音条才放）。
    """
    song = str(args.get("song") or "").strip()
    artist = str(args.get("artist") or "").strip()
    url = str(args.get("url") or "").strip()
    if not song and not url:
        return _fail("要翻唱就得给歌名（song），或者给一个音频直链（url）。")
    from app.modules.voice.service import voice_service_enabled
    if not voice_service_enabled():
        return _fail("语音服务已关闭，请先在声音页启用")
    cfg = _cfg()

    # 本机资产盘点 —— 缺了就如实说，**绝不下载**
    py_path = _rvc_python(cfg)
    rvc_root = _rvc_root(cfg)
    weight = _rvc_weight_path(cfg)
    fetch_script = _fetch_script_path(cfg)
    if not py_path.is_file():
        note = "已找到本地音色，仍需恢复独立的推理环境。" if weight.is_file() else ""
        return _fail("RVC 解释器不在本机：%s。%s不会自动下载或安装。" % (py_path, note))
    if not rvc_root.is_dir():
        return _fail("RVC 项目不在本机：%s（本工具不会下载任何东西）。" % rvc_root)
    if not weight.is_file():
        return _fail("音色不在本地：%s（不会自动下载模型权重）。" % weight)
    if not fetch_script.is_file():
        return _fail("下载脚本不在本机：%s（本工具不会下载任何东西）。" % fetch_script)

    missing = _rvc_program_missing(cfg, cover=True)
    if missing:
        return _fail("翻唱推理程序不完整，缺少 %s。请检查 RVC 安装目录。" % "、".join(missing))

    job_id = _job_id("cover")
    _start_job(cfg, "sing", "mcp_voice_sing",
               lambda: _cover_worker(cfg, args, song, artist, url, job_id),
               job_id=job_id, text=song, retry_args=args)
    head = ("已经受理：开始翻唱《%s》%s。"
            % (song or "这首歌", ("（%s）" % artist) if artist else ""))
    return _accepted(job_id, head,
                     hint="「这就去翻」/「我去唱一下，等我一会儿~」/"
                          "「要下载再分离人声，跑几分钟，好了直接发你」，挑一个或者自己写")


# ---------------------------------------------------------------------------
# voice_sing：走本机 RVC（复用 E:\SnowLuma\rvc_sing.py）
# ---------------------------------------------------------------------------

def _warm_rvc_check(cfg: dict) -> None:
    """在后台线程里做 RVC 解释器自检（**不中途杀它**）。

    墙钟上限给得宽（300 秒）是有意的：真在跑的探针（import 一串模块）
    可以慢，慢不等于卡。真正拦住「启动之后一步都不走」的是**启动看门狗**
    （rvc.probe_watchdog_s，默认 10 秒没进展就判卡死）—— 所以探针不会再
    冻 300 秒。失败结果进失败缓存，默认 15 分钟内不再探。
    """
    global _RVC_WARM_THREAD
    th = _RVC_WARM_THREAD
    if th is not None and th.is_alive():
        return
    def _run():
        try:
            ok, why = _check_rvc_python(cfg, timeout=300.0)
            if not ok:
                log.info("RVC 自检没过：%s", why)
        except Exception as e:  # noqa: BLE001
            log.debug("RVC 自检异常：%s", e)
    th = threading.Thread(target=_run, daemon=True, name="rvc-selfcheck")
    _RVC_WARM_THREAD = th
    th.start()


def _ensure_tts_running(cfg: dict) -> tuple:
    """TTS 没起就**自动拉起**它（桌宠自己起，主人不用管）。

    返回 (好?, 说明)。
    - 先探一下 tts_url；在线就直接过（绝大多数情况）。
    - 离线 → 按配置里的 tts_start_cmd 起一个进程，等到它有响应为止。
    - 起不来 / 等超时 → 如实说，**不假装**。
    """
    from app.modules.voice.service import voice_service_enabled
    if not voice_service_enabled():
        return False, "语音服务已关闭"
    url = str(cfg.get("tts_url") or "http://127.0.0.1:9880")
    ok, _detail = _probe_tts(url, timeout=4.0)
    if ok:
        return True, "TTS 已在线"
    cmd = str(cfg.get("tts_start_cmd") or "").strip()
    if not cmd:
        return False, ("GPT-SoVITS 服务没启动（%s），且没配 tts_start_cmd，"
                       "没法自动拉起" % url)
    script = _abs(cmd)
    if not script.is_file():
        return False, "GPT-SoVITS 启动脚本不在：%s" % script
    timeout = float(cfg.get("tts_start_timeout_s") or 180)
    log.info("TTS 不在线 → 自动启动：%s", script)
    try:
        subprocess.Popen(
            ["cmd", "/c", str(script)],
            cwd=str(_abs(".")),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=(getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                           if os.name == "nt" else 0),
        )
    except Exception as e:  # noqa: BLE001
        return False, "自动启动 GPT-SoVITS 失败：%s" % (str(e) or type(e).__name__)
    # 等它起来（GPT-SoVITS 首次加载模型要几十秒）
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not voice_service_enabled():
            return False, "语音服务已关闭"
        time.sleep(3.0)
        ok, _ = _probe_tts(url, timeout=4.0)
        if ok:
            return True, "TTS 已启动"
    return False, ("GPT-SoVITS 启动超时（等了 %d 秒还没起来，%s）"
                   % (int(timeout), url))


def _sing_worker(cfg: dict, lyrics: str, out: Path, speed: float,
                 seed: int, base: float) -> tuple:
    """后台跑一次 RVC 唱歌。返回 (成功?, 信息)。"""
    rvc = _rvc_cfg(cfg)
    # 自检**放到后台线程**里跑，不挡着这次的合成：
    #   · 它要起一个 python import torch（机器忙时几十秒起）→ 挡着合成太蠢；
    #   · 更要命的是：等它超时就把那个进程**砍在 import 中间** → CUDA 上下文
    #     被搞坏 → 紧接着的 RVC 推理会卡在 CUDA 初始化上（本机实测：直接调
    #     34 秒能跑完，走 MCP 卡到 600 秒超时）。
    # 所以：**只等它「已经好了没有」，不等它做完，也不中途杀它**。
    _warm_rvc_check(cfg)
    # **先看 TTS 在不在**：唱歌要先用 GPT-SoVITS 把歌词合成人声，
    # TTS 没起的话后面只会报一句没头没脑的「RVC 返回码 1」（实测如此），
    # 主人完全看不出是哪个服务没启动。
    tts_ok, tts_why = _ensure_tts_running(cfg)
    if not tts_ok:
        return False, {"error": "合成失败：%s" % tts_why}
    report_stage("合成人声中")
    py_path = _rvc_python(cfg)
    script_path = _abs(rvc.get("sing_script") or "")
    rvc_root = _rvc_root(cfg)
    cmd = [str(py_path), str(script_path),
           "--text", lyrics,
           "--out", str(out),
           "--model", str(rvc.get("model") or "da_fei_yu.pth")]
    cmd += ["--speed", str(speed)]
    cmd += ["--seed", str(seed)]
    cmd += ["--base", str(base)]
    # 参考音频用**项目配置里那个音色目录**（rvc_sing.py 里写死的那条路径
    # 在本机不存在 —— 目录名是「大肥鱼」，脚本里写的是「飞鱼」，
    # TTS 那边会直接 400）。这里显式传本机真实存在的那份。
    ref_wav = _abs(cfg.get("voice_dir") or "voice/大肥鱼") / "dfy_ref.wav"
    if ref_wav.is_file():
        cmd += ["--ref-audio", str(ref_wav)]
        lab = ref_wav.with_suffix(".lab")
        if lab.is_file():
            try:
                prompt = lab.read_text(encoding="utf-8", errors="replace").strip()
            except OSError:
                prompt = ""
            if prompt:
                cmd += ["--ref-text", prompt]

    timeout = float(rvc.get("timeout_s") or 180)
    report_stage("音转音中")
    try:
        code, sout, serr = _run_proc(
            cmd, cwd=str(rvc_root) if rvc_root.is_dir() else None,
            timeout=timeout, env=_rvc_env(cfg),
            startup_watchdog_s=_stage_watchdog_s(rvc, "sing"),
            label="RVC 唱歌脚本", stage="音转音（唱歌）",
            config_key=_stage_watchdog_key("sing"))
    except Exception as e:  # noqa: BLE001
        return False, {"error": "唱歌失败：跑不动 RVC 脚本（%s）。"
                                % (str(e) or type(e).__name__)}
    blob = (serr or "") + "\n" + (sout or "")
    if code == PROC_STARTUP_STUCK:
        return False, {"error": "唱歌失败：%s" % _proc_reason(serr)}
    if code == PROC_TIMEOUT:
        # stdout 也要看：脚本的进度都打在 stdout（stderr 只有错误）。
        _tail = [x for x in ((sout or "") + (blob or "")).splitlines()
                  if x.strip()][-4:]
        _d = ("；它最后说：" + " / ".join(_tail)) if _tail else ""
        return False, {"error": "唱歌失败：RVC 推理超过 %d 秒还没结束（唱的是 %d 个字），已放弃"
                                "（整棵进程树都杀掉了）。%s"
                                % (int(timeout), len(str(lyrics)), _d)}
    if not out.is_file() or out.stat().st_size <= 0:
        tail = [x for x in blob.strip().splitlines() if x.strip()]
        detail = tail[-1][:300] if tail else "（没有输出）"
        return False, {"error": "唱歌失败：没有产出音频。RVC 返回码 %s，最后一行：%s"
                                % (code, detail)}
    if code != 0:
        tail = [x for x in blob.strip().splitlines() if x.strip()]
        detail = tail[-1][:300] if tail else "（没有输出）"
        return False, {"error": "唱歌失败：RVC 返回码 %s，最后一行：%s"
                                % (code, detail)}

    size, dur = _wav_info(out)
    # 结构化旁路文件：给界面做语音条用（模型看不到它）
    write_voice_meta(out, "sing", dur, size, lyrics)
    return True, {"path": str(out), "duration": dur, "size": size, "text": lyrics,
                  "note": "旋律是按这段词现编的调（seed=%d，基准 %.0f Hz）。"
                          % (seed, base)}


def handle_sing(args: dict) -> dict:
    """voice_sing：用本机 RVC 唱歌。

    给了 song / url → **翻唱**；只给 lyrics → 按旋律唱一段词（旋律是现编的调）。
    **立刻返回** —— RVC 推理在后台线程里跑。
    合成好了**不会自动播放**（点语音条才放）。
    """
    if str(args.get("song") or "").strip() or str(args.get("url") or "").strip():
        return handle_cover(args)
    lyrics = str(args.get("lyrics") or args.get("text") or "").strip()
    if not lyrics:
        return _fail("要唱歌得给歌名（song，翻唱那首歌）或歌词（lyrics，按旋律唱一段）。")
    from app.modules.voice.service import voice_service_enabled
    if not voice_service_enabled():
        return _fail("语音服务已关闭，请先在声音页启用")
    cfg = _cfg()
    rvc = _rvc_cfg(cfg)

    py_path = _rvc_python(cfg)
    script_path = _abs(rvc.get("sing_script") or "")
    weight = _rvc_weight_path(cfg)

    # 逐项检查本机资产 —— 缺了就如实说「音色不在本地」，**绝不下载**
    if not py_path.is_file():
        note = "已找到本地音色，仍需恢复独立的推理环境。" if weight.is_file() else ""
        return _fail("RVC 解释器不在本机：%s。%s不会自动下载或安装。" % (py_path, note))
    if not script_path.is_file():
        return _fail("唱歌脚本不在本机：%s（本工具不会下载任何东西）。" % script_path)
    if not weight.is_file():
        return _fail("音色不在本地：%s（不会自动下载模型权重）。" % weight)

    missing = _rvc_program_missing(cfg)
    if missing:
        return _fail("唱歌推理程序不完整，缺少 %s。请检查 RVC 安装目录。" % "、".join(missing))

    try:
        speed = args.get("speed")
        speed = float(speed) if speed is not None else float(rvc.get("sing_speed") or 0.92)
    except (TypeError, ValueError):
        speed = 0.92
    speed = max(0.5, min(1.5, speed))

    try:
        seed = args.get("seed")
        seed = int(seed) if seed is not None else random.randint(1, 10 ** 6)
    except (TypeError, ValueError):
        seed = random.randint(1, 10 ** 6)

    try:
        base = args.get("base")
        base = float(base) if base is not None else float(rvc.get("sing_base") or 329.63)
    except (TypeError, ValueError):
        base = 329.63

    job_id = _job_id("sing")
    out = _out_dir(cfg) / ("%s.wav" % job_id)
    _start_job(cfg, "sing", "mcp_voice_sing",
               lambda: _sing_worker(cfg, lyrics, out, speed, seed, base),
               job_id=job_id, text=lyrics, retry_args=args)
    return _accepted(job_id, "已经受理：开始按旋律唱这段词（要跑一会儿 RVC）。",
                     hint="「这就开唱」/「我去唱一下，等我一会儿~」/"
                          "「按旋律哼一段，跑完直接发你」，挑一个或者自己写")


# ---------------------------------------------------------------------------
# voice_status：只读盘点
# ---------------------------------------------------------------------------

def voice_status_payload(cfg: Optional[dict] = None,
                         timeout: float = 4.0, service_enabled: Optional[bool] = None) -> dict:
    """本机语音资产盘点（**结构化**）—— mcp_voice_status 与控制台共用这一份。

    界面（控制台）要的是结构化字段，模型要的是人话；
    两边都从这一个函数出，别各写一份（写两份一定会走歪）。
    """
    cfg = _cfg() if cfg is None else cfg
    if service_enabled is None:
        from app.modules.voice.service import voice_service_enabled
        service_enabled = voice_service_enabled()
    url = str(cfg.get("tts_url") or "http://127.0.0.1:9880")
    rvc = _rvc_cfg(cfg)
    py_path = _rvc_python(cfg)
    script_path = _abs(rvc.get("sing_script") or "")
    weight = _rvc_weight_path(cfg)
    fetch_script = _fetch_script_path(cfg)
    sep_model, _sep_dir = _separate_model(cfg)

    from app.modules.voice.service import voice_character
    character = voice_character()
    api_engine = character.tts_engine in ("xiaomi", "openai", "minimax")
    configured = False
    if api_engine:
        prefix = "openai_tts" if character.tts_engine == "openai" else character.tts_engine
        url = getattr(character, prefix + "_base_url")
        configured = bool(getattr(character, prefix + "_api_key"))
        tts_up = None
        tts_detail = ("云端已配置，连通性以试听结果为准" if configured else "尚未配置语音 API Key")
        if not service_enabled:
            tts_detail = "语音服务已关闭"
    else:
        tts_up, tts_detail = _probe_tts(url, timeout=timeout) if service_enabled else (False, "语音服务已关闭")
    # 解释器：**在不在**（exists）和**能不能跑**（probe）分开报 ——
    # 只报 is_file() 的话，卡死在启动上的解释器也会显示「就绪」。
    py_exists = py_path.is_file()
    probe_state, probe_at, probe_detail = _rvc_probe_state(cfg) if service_enabled else ("disabled", 0, "语音服务已关闭")

    missing = _rvc_program_missing(cfg)
    cover_missing = _rvc_program_missing(cfg, cover=True)
    models = []
    for mp in _rvc_models(cfg):
        try:
            msize = mp.stat().st_size
        except OSError:
            continue
        models.append({"name": mp.name, "path": str(mp), "size": msize,
                       "size_kb": _human_kb(msize)})
    wdir = weight.parent if weight.is_file() or not models else Path(models[0]["path"]).parent
    issues = []
    if not py_exists:
        issues.append("独立解释器")
    elif probe_state in ("failed", "timeout"):
        issues.append("可用的解释器（自检未通过）")
    if missing:
        issues.append("推理程序")
    if not script_path.is_file():
        issues.append("唱歌脚本")
    if not weight.is_file():
        issues.append("指定音色")
    if issues:
        runtime_detail = ("已找到指定音色，" if weight.is_file() else "") + "缺少" + "、".join(issues)
    else:
        runtime_detail = "唱歌文件齐全，" + ("解释器自检通过" if probe_state == "ok" else "尚未验证推理")

    # 本机情绪参考库
    emotions = []
    for ename, wav, prompt in _local_emotions(cfg):
        try:
            esize = wav.stat().st_size
        except OSError:
            esize = 0
        emotions.append({"name": ename, "label": EMOTION_LABELS.get(ename, ename),
                         "path": str(wav), "size": esize, "prompt": prompt})

    try:
        wsize = weight.stat().st_size if weight.is_file() else 0
    except OSError:
        wsize = 0
    try:
        ssize = sep_model.stat().st_size if sep_model is not None else 0
    except OSError:
        ssize = 0

    return {
        "service_enabled": service_enabled,
        "tts": {"url": url, "up": tts_up, "detail": tts_detail,
                "engine": character.tts_engine, "cloud": api_engine, "configured": configured},
        "rvc": {
            "root": str(_rvc_root(cfg)),
            "program_missing": missing,
            "cover_missing": cover_missing,
            "runtime_detail": runtime_detail,
            "runtime_files_ok": not issues,
            "python": str(py_path),
            # python_ok 老字段保留（面板/仪表盘都在读它）= 文件在不在；
            # 想只知道「真能不能跑」请看 probe + probe_at。
            "python_ok": py_exists,
            "python_exists": py_exists,
            "python_probe": probe_state,
            "python_probe_at": probe_at,
            "python_probe_time": _clock(probe_at),
            "python_probe_detail": probe_detail,
            "sing_script": str(script_path),
            "sing_script_ok": script_path.is_file(),
            "weight": str(weight),
            "weight_ok": weight.is_file(),
            "weight_size": wsize,
            "fetch_script": str(fetch_script),
            "fetch_script_ok": fetch_script.is_file(),
            "separate_model": str(sep_model) if sep_model is not None else "",
            "separate_model_ok": sep_model is not None,
            "separate_model_size": ssize,
            "separate_model_name": str(rvc.get("separate_model")
                                       or "bs_roformer_anvuew_sdr_12.45.ckpt"),
            "voice_lib": str(_voice_lib_path(cfg)),
        },
        "models": models,
        "model_count": len(models),
        "weights_dir": str(wdir),
        "emotions": emotions,
        "emotion_count": len(emotions),
        "emotion_dir": str(_emotion_dir(cfg)),
        "voice_dir": str(_abs(cfg.get("voice_dir") or "voice/大肥鱼")),
        # 只读盘点不许顺手建目录（status 被控制台频繁调用）
        "out_dir": str(_abs(cfg.get("output_dir") or "data/voice_out")),
        "search_backend": _search_backend_text(),
    }


def handle_status(args=None) -> dict:
    """voice_status：报本机语音服务 / 音色盘点。

    文本**从结构化盘点里渲染**（voice_status_payload）——
    控制台的「语音」Tab 用的是同一份数据，不会跟这里说两套。
    """
    data = voice_status_payload()
    tts = data["tts"]
    rvc = data["rvc"]
    lines = ["本机语音服务状态："]

    lines.append("- TTS 合成服务（%s）：%s" % (tts["url"], tts["detail"]))
    if not rvc["python_exists"]:
        lines.append("- RVC 解释器（%s）：不在本机" % rvc["python"])
    elif rvc["python_probe"] == "ok":
        lines.append("- RVC 解释器（%s）：就绪（探针 ok，%s 探的）"
                     % (rvc["python"], _clock(rvc["python_probe_at"])))
    elif rvc["python_probe"] == "unknown":
        lines.append("- RVC 解释器（%s）：文件在，但**还没探过**它能不能跑"
                     % rvc["python"])
    else:
        lines.append("- RVC 解释器（%s）：文件在，但**探针没过**（%s，%s 探的）：%s"
                     % (rvc["python"], rvc["python_probe"],
                        _clock(rvc["python_probe_at"]),
                        rvc["python_probe_detail"]))
    lines.append("- RVC 本地检查：" + rvc["runtime_detail"])
    lines.append("- RVC 唱歌脚本（%s）：%s"
                 % (rvc["sing_script"], "就绪" if rvc["sing_script_ok"] else "不在本机"))
    if rvc["weight_ok"]:
        lines.append("- 本机音色权重：%s（%s）"
                     % (Path(rvc["weight"]).name, _human_kb(rvc["weight_size"])))
    else:
        lines.append("- 本机音色权重：音色不在本地（%s），**不会自动下载**。"
                     % rvc["weight"])

    if data["models"]:
        lines.append("- 本机音色库（共 %d 个权重文件）：%s"
                     % (data["model_count"],
                        "、".join(m["name"] for m in data["models"])))
    else:
        lines.append("- 本机音色库：音色不在本地（%s 下没有 .pth）"
                     % data["weights_dir"])

    if data["emotions"]:
        lines.append("- 情绪参考（%s）：%s"
                     % (data["emotion_dir"],
                        "、".join(e["label"] for e in data["emotions"])))
    else:
        lines.append("- 情绪参考：不在本地（%s）" % data["emotion_dir"])

    # 翻唱链路的本机资产（找歌 → 下载 → 分离 → 音转音 → 混伴奏）
    lines.append("- 翻唱下载脚本（%s）：%s"
                 % (rvc["fetch_script"],
                    "就绪" if rvc["fetch_script_ok"] else "不在本机"))
    if rvc["separate_model_ok"]:
        lines.append("- 人声分离模型（%s）：就绪（%s）"
                     % (Path(rvc["separate_model"]).name,
                        _human_kb(rvc["separate_model_size"])))
    else:
        lines.append("- 人声分离模型：不在本地（%s），**不会自动下载**；"
                     "没有它就分不开人声和伴奏（翻唱会退化成整段换调）。"
                     % rvc["separate_model_name"])
    lines.append("- 翻唱语音库：%s" % rvc["voice_lib"])
    lines.append("- 搜索后端：%s" % data["search_backend"])

    lines.append("- 语音产物目录：%s" % data["out_dir"])
    lines.append("不可用的服务对应的工具会失败，其余工具不受影响。"
                 "本工具只读探测，**不会下载任何模型**。")
    return _ok("\n".join(lines))


# ---------------------------------------------------------------------------
# MCP 主循环
# ---------------------------------------------------------------------------

def handle_call(name: str, arguments: dict) -> dict:
    """处理 tools/call，返回 MCP 格式 result。"""
    arguments = arguments or {}
    try:
        if name == "speak":
            return handle_speak(arguments)
        if name == "sing":
            return handle_sing(arguments)
        if name == "status":
            return handle_status(arguments)
    except Exception as e:  # noqa: BLE001
        log.exception("voice tool %s 异常", name)
        return _fail("%s 执行出错：%s" % (name, str(e) or type(e).__name__))
    return _fail("未知工具：%s" % name)


def _force_utf8_stdio() -> None:
    """把 stdin/stdout 强制成 UTF-8（MCP stdio 传输规定 UTF-8）。"""
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except Exception:  # noqa: BLE001
            pass


def send(req_id, result=None, error=None) -> None:
    msg = {"jsonrpc": "2.0", "id": req_id}
    if error is not None:
        msg["error"] = error
    else:
        msg["result"] = result
    sys.stdout.write(json.dumps(msg, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def run_server() -> None:
    """主循环：stdin 一行行读 JSON-RPC，stdout 输出。"""
    log.info("MCP voice_server 启动（project_root=%s）", PROJECT_ROOT)
    while True:
        line = sys.stdin.readline()
        if not line:
            break
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        req_id = msg.get("id")
        method = msg.get("method", "")
        params = msg.get("params", {}) or {}

        if method == "initialize":
            send(req_id, {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "voice_server", "version": "1.0.0"},
            })
            continue
        if method == "notifications/initialized":
            continue
        if method == "tools/list":
            send(req_id, {"tools": TOOLS})
            continue
        if method == "tools/call":
            name = params.get("name", "")
            args = params.get("arguments", {}) or {}
            send(req_id, handle_call(name, args))
            continue
        if req_id is not None:
            send(req_id, None, error={"code": -32601, "message": "未知方法：%s" % method})


def main():
    _force_utf8_stdio()
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    ap = argparse.ArgumentParser()
    ap.add_argument("--probe", action="store_true",
                    help="只跑一次 voice_status 就退出（自检用）")
    args = ap.parse_args()
    if args.probe:
        # --probe 是**只读**自检：不建目录、不动任务文件
        print(handle_status()["content"][0]["text"])
        return
    # 启动先回收上一轮的孤儿任务：桌宠在下班路上被关掉时，
    # 那些任务文件永远停在 pending，聊天窗只能干等到超时才说「超时了」。
    try:
        recover_orphan_jobs()
    except Exception as e:  # noqa: BLE001
        log.warning("回收孤儿语音任务失败：%s", e)
    run_server()


if __name__ == "__main__":
    main()
