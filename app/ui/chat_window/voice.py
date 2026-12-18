"""聊天音频播放、后台语音任务恢复与自动朗读。"""
from __future__ import annotations

import logging
import re
import time
from pathlib import Path
from app.core.qt.qt_compat import QTextCursor
from .message import Message
from .utils import (_VOICE_JOB_SUFFIX, _VOICE_KIND, _voice_meta_settings,
                    _voice_play_key, read_voice_job, voice_job_id, voice_job_path)

log = logging.getLogger(__name__)


def _theme_color(name: str) -> str:
    """令牌名 → 当前主题色值（富文本格式要实色，不能写 @令牌）。"""
    from app.core.qt.qt_compat import QApplication
    from app.core.qt.ui_theme import current_token
    return current_token(name, QApplication.instance())


def _job_time_value(value) -> float:
    """任务 json 里的一个时间字段 → epoch 秒；读不懂返回 0.0。

    deadline / pid / heartbeat / stage 这些字段是**别人并行加的**，界面这边
    只读、不依赖：写成数字、数字字符串、ISO 串（带不带时区）都得认出来。
    """
    if value is None or isinstance(value, bool):
        return 0.0
    if isinstance(value, (int, float)):
        v = float(value)
        # 毫秒时间戳（1e11 量级 = 1973 年以后不会出现的秒数）→ 折算成秒
        return v / 1000.0 if v > 1e11 else v
    text = str(value).strip()
    if not text:
        return 0.0
    try:
        v = float(text)
        return v / 1000.0 if v > 1e11 else v
    except ValueError:
        pass
    try:
        import datetime as _dt
        return _dt.datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except Exception:  # noqa: BLE001
        return 0.0


def _voice_job_deadline(job: dict) -> float:
    """任务 json 的 `deadline`（epoch 秒）；没有 / 读不懂 → 0.0。

    0.0 的语义是「这份 json 没有截止时刻」→ 调用方回落到老逻辑
    （登记时间 + job_timeout_s）。缺字段必须能跑，见 _voice_job_expired。
    """
    if not isinstance(job, dict):
        return 0.0
    return _job_time_value(job.get("deadline"))


class _VoiceClipPlayer:
    """聊天窗自己的音频播放器：**同一时间只放一条**，stop() 停得住。

    为什么不直接用 app.modules.voice.voice.play_audio_file：那个入口只回 True/False，
    拿不到播放进程的句柄 —— 主人连点几次播放按钮就会起好几个 ffplay 一起响
    （实测叠音），聊天窗关掉也没人收尸（进程泄漏）。
    这里自己拿着句柄：play 之前先 stop，关窗再 stop 一次。
    """

    def __init__(self) -> None:
        self._proc = None        # ffplay 子进程（没有 = None）
        self._backend = ""       # 这一条用的是哪个后端
        self.path = ""           # 正在放（或刚放完）的那条音频

    def play(self, path, duration: float = 0.0) -> bool:
        """放一条音频 —— 放之前先把上一条停掉，绝不叠着放。"""
        self.stop()
        p = Path(str(path or ""))
        self.path = str(p)
        if not p.is_file():
            return False
        # 一、ffplay：有进程句柄，stop() 能真的掐掉它
        try:
            import shutil
            ffplay = shutil.which("ffplay")
        except Exception:  # noqa: BLE001
            ffplay = None
        if ffplay:
            args = [ffplay, "-nodisp", "-autoexit", "-loglevel", "error",
                    "-hide_banner"]
            dur = float(duration or 0.0)
            if dur > 0:
                args.extend(["-t", "%.1f" % (dur + 0.5)])
            args.append(str(p))
            try:
                import subprocess
                self._proc = subprocess.Popen(
                    args, stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                self._backend = "ffplay"
                return True
            except Exception as e:  # noqa: BLE001
                log.warning("播放语音失败（ffplay）%s：%s", p.name, e)
                self._proc = None
        # 二、winsound：单通道异步播放，新的一条自动顶掉旧的
        try:
            import winsound
            winsound.PlaySound(
                str(p),
                winsound.SND_FILENAME | winsound.SND_ASYNC
                | winsound.SND_NODEFAULT)
            self._backend = "winsound"
            return True
        except Exception as e:  # noqa: BLE001
            log.warning("播放语音失败（winsound）%s：%s", p.name, e)
        # 三、pygame：同一个 mixer，load 之前先 stop
        try:
            import pygame
            if not pygame.mixer.get_init():
                pygame.mixer.init()
            pygame.mixer.music.stop()
            pygame.mixer.music.load(str(p))
            pygame.mixer.music.play()
            self._backend = "pygame"
            return True
        except Exception as e:  # noqa: BLE001
            log.warning("播放语音失败（pygame）%s：%s", p.name, e)
            return False

    def still_playing(self):
        if self._proc is not None:
            return self._proc.poll() is None
        if self._backend == "pygame":
            import pygame
            return pygame.mixer.get_init() and pygame.mixer.music.get_busy()
        return False

    def stop(self) -> None:
        """把正在放的这条停下来（切条 / 关窗 / 播新的之前都走这里）。"""
        proc, self._proc = self._proc, None
        if proc is not None:
            try:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=1)
                    except Exception:  # noqa: BLE001
                        proc.kill()
            except Exception as e:  # noqa: BLE001
                log.debug("收播放进程失败：%s", e)
        backend, self._backend = self._backend, ""
        try:
            if backend == "winsound":
                import winsound
                winsound.PlaySound(None, winsound.SND_PURGE)
            elif backend == "pygame":
                import pygame
                pygame.mixer.music.stop()
        except Exception as e:  # noqa: BLE001
            log.debug("停语音失败：%s", e)


class ChatVoice:
    _TTS_SENT_END = re.compile(r"[。！？!?\n;；]+")

    def _voice_player_obj(self):
        """拿这个窗口的播放器（懒创建：主人不点播放就不占一个进程位）。"""
        player = getattr(self, "_voice_player", None)
        if player is None:
            factory = type(self)._VOICE_PLAYER_FACTORY
            player = factory() if factory is not None else _VoiceClipPlayer()
            self._voice_player = player
        return player

    def _stop_voice_playback(self) -> None:
        """停掉正在放的声音，并撤掉「正在播放」高亮。

        切条（播新的之前）/ 关窗都走这里 —— 不然那条音频会一直响到自然结束，
        连点几次播放就叠成一片（owner 实测的叠音）。
        """
        player = getattr(self, "_voice_player", None)
        if player is not None:
            try:
                player.stop()
            except Exception as e:  # noqa: BLE001
                log.debug("停语音失败：%s", e)
        self._voice_player_path = ""
        try:
            self._voice_play_timer.stop()
        except Exception:  # noqa: BLE001
            pass
        self._on_voice_play_finished()

    def _play_voice_artifact(self, path: str) -> None:
        """播放一条语音产物（后台放，不打扰聊天）。

        点了就响：**不弹窗、不抢焦点、不动滚动条、不动聊天内容**。
        放不出来只在光标处冒一句提示 + 记日志，不打断主人的阅读。

        **幂等**：同一时间只有一条音频在响。再点同一条 = 从头重放一次，
        点别的条 = 先把上一条停掉 —— 原来是「起一个后台进程就不管了」，
        连点几次就叠着放（owner 实测）。

        「正在播放」的样子 = 播放按钮自己换个颜色（见 _apply_voice_playing_format）——
        **只改那一个按钮的字符格式**，文档不重建、不重排，
        聊天区的文字 / 消息条数 / 滚动位置在点播放前后一模一样。
        """
        try:
            p = Path(str(path or ""))
        except Exception:  # noqa: BLE001
            return
        if not p.is_file():
            self._voice_play_hint("音频文件已经不在了")
            return
        dur = 0.0
        try:
            dur = float(self._voice_dur_map.get(str(p), 0.0) or 0.0)
        except Exception:  # noqa: BLE001
            dur = 0.0
        player = self._voice_player_obj()
        # 播新的之前先把旧的停掉：同一时间只允许一条在响
        self._stop_voice_playback()
        ok = False
        try:
            ok = bool(player.play(p, dur))
        except Exception as e:  # noqa: BLE001
            log.warning("播放语音失败 %s：%s", p, e)
        if not ok:
            self._voice_play_hint("语音没放出来：本机没有可用的播放器")
            return
        self._voice_player_path = str(p)
        self.clip_playing.emit(True)
        if not dur and p.suffix.lower() == ".wav":
            import wave
            try:
                with wave.open(str(p)) as clip:
                    dur = clip.getnframes() / max(1, clip.getframerate())
            except (wave.Error, OSError, EOFError):
                pass
        # 正在播放：按钮高亮 + 定时撤掉
        key = _voice_play_key(str(p))
        self._voice_playing_key = key
        self._apply_voice_playing_format(key, True)
        # 播完撤高亮（按元数据时长计时；读不到时长就按 3 秒算）
        self._voice_play_timer.start(max(300, int((dur or 3.0) * 1000) + 200))

    def _on_voice_play_finished(self) -> None:
        """语音放完了：把「正在播放」的高亮撤掉（只动那一个按钮）。"""
        if self._voice_player_path and getattr(self._voice_player, "still_playing", lambda: False)():
            self._voice_play_timer.start(250)
            return
        self._voice_player_path = ""
        key = getattr(self, "_voice_playing_key", "") or ""
        self._voice_playing_key = ""
        if key:
            self.clip_playing.emit(False)
            self._apply_voice_playing_format(key, False)

    def _apply_voice_playing_format(self, key: str, playing: bool) -> None:
        """给某条语音的播放按钮换状态（播放中 = 「正在响」的图标 + 高亮）。

        只改**那一个按钮**的字符格式（图标 / 前景色 / 背景色）——
        文档不重建、不重排：聊天区的文字、消息条数、滚动位置一个字都不变。
        """
        if not key:
            return
        try:
            from PyQt5.QtGui import QBrush, QColor, QTextCharFormat
            doc = self.chat_view.document()
            href = "#vp-%s" % key
            cursor = self.chat_view.textCursor()
            block = doc.begin()
            while block.isValid():
                it = block.begin()
                while not it.atEnd():
                    frag = it.fragment()
                    if frag.isValid() and frag.charFormat().anchorHref() == href:
                        # 复制原格式（锚点 href 在格式里，不能整个换掉）
                        fmt = QTextCharFormat(frag.charFormat())
                        if playing:
                            # 记下原样，放完原样换回去（别把按钮底色弄丢）
                            self._voice_saved_fmt = fmt
                            fmt.setBackground(QBrush(QColor(_theme_color("accent-bg"))))
                            fmt.setForeground(QBrush(QColor(_theme_color("accent-d"))))
                        else:
                            saved = getattr(self, "_voice_saved_fmt", None)
                            if saved is not None:
                                fmt = QTextCharFormat(saved)
                            self._voice_saved_fmt = None
                        cursor.setPosition(frag.position())
                        cursor.setPosition(
                            frag.position() + max(1, len(frag.text())),
                            QTextCursor.MoveMode.KeepAnchor)
                        cursor.setCharFormat(fmt)
                    it += 1
                block = block.next()
        except Exception as e:  # noqa: BLE001
            log.debug("语音条播放态没画上：%s", e)

    def _voice_play_hint(self, text: str) -> None:
        """播放失败时冒一句提示（不弹窗、不抢焦点、不动滚动）。"""
        log.warning("语音条：%s", text)
        try:
            from PyQt5.QtGui import QCursor
            from PyQt5.QtWidgets import QToolTip
            view = getattr(self, "chat_view", None)
            QToolTip.showText(QCursor.pos(), text, view)
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------
    # 语音合成：先回复，后合成
    # ------------------------------------------------------------------
    #
    # 语音工具是**两段式**的：它立刻返回一句「已经受理」，真的合成在后台跑。
    # 这里盯住**还在 pending 的那几个任务**：
    #   · 合成好了 → 往聊天里补一条带语音条的消息（主人点一下才放）；
    #   · 合成失败 → 往聊天里补一条「合成失败：…」（不装没发生）。
    # 没有 pending 任务时定时器是**停着的** —— 不扫产物目录，不费电。

    @staticmethod
    def _voice_job_poll_ms() -> int:
        """盯合成任务的轮询间隔（毫秒）。"""
        try:
            from app.modules.voice.voice import load_voice_settings
            cfg = load_voice_settings() or {}
            ms = int(cfg.get("job_poll_interval_ms") or 1000)
        except Exception:  # noqa: BLE001
            ms = 1000
        return max(200, min(5000, ms))

    @staticmethod
    def _voice_job_timeout_s() -> float:
        """等一次合成最多等多久（秒）。

        超过就把这次任务**如实说成超时**并放弃盯它 ——
        不然语音 server 要是中途挂了，任务永远停在 pending，
        这个表就永远转下去。
        """
        try:
            from app.modules.voice.voice import load_voice_settings
            cfg = load_voice_settings() or {}
            sec = float(cfg.get("job_timeout_s") or 3600)
        except Exception:  # noqa: BLE001
            sec = 3600.0
        return max(60.0, sec)

    def _track_voice_job(self, name: str, args: str, result: str) -> None:
        """语音工具的结果里带任务号 → 登记成「在跑的合成」。"""
        if name not in _VOICE_KIND:
            return
        job_id = voice_job_id(result)
        if not job_id:
            return
        # 顺手读一眼任务 json：里面有 stage（下载中 / 分离中 / 音转音中）
        # 和 deadline（生产端自己的截止时刻）。**都是可选字段** —— 没有就
        # 按老逻辑来（界面不依赖别人先加字段）。
        job = read_voice_job(job_id)
        self._voice_pending_jobs[job_id] = {
            "job_id": job_id,
            "tool": name,
            "args": args or "{}",
            "result": result or "",
            "since": time.time(),
            "stage": str(job.get("stage") or ""),
            "shown_stage": str(job.get("stage") or ""),
            "deadline": _voice_job_deadline(job),
        }
        # 这一轮自己发起的合成才允许把这一轮的 run 按在「进行中」
        if getattr(self, "_trace_run_id", None):
            mine = getattr(self, "_run_voice_jobs", None)
            if mine is None:
                mine = self._run_voice_jobs = set()
            mine.add(job_id)
        if not self._voice_job_timer.isActive():
            self._voice_job_timer.start()

    def _voice_job_expired(self, job_id: str, job: dict) -> bool:
        """这次合成是不是**该判死**了。

        判据优先用任务 json 自己的 `deadline`（生产端算出来的截止时刻）：
        服务端 1800 秒就放弃，而界面原来只看 job_timeout_s（3600）——
        于是「服务端早停了，界面还空转半小时」。
        老版本 json 没有 deadline → 回落到老逻辑（登记时间 + job_timeout_s）。
        """
        now = time.time()
        deadline = _voice_job_deadline(job) or float(
            self._voice_pending_jobs.get(job_id, {}).get("deadline") or 0.0)
        if deadline > 0:
            return now >= deadline
        since = float(self._voice_pending_jobs.get(job_id, {}).get("since") or 0.0)
        return bool(since) and (now - since) > self._voice_job_timeout_s()

    def _voice_job_pending_stage(self, name: str, result: str) -> str:
        """这一行语音工具**现在**还在不在跑；在跑的话返回给主人看的阶段文案。

        返回 ""（没在跑）/ "进行中" / "进行中·分离中"。
        stage 是别人并行加的字段（下载中 / 分离中 / 音转音中）——
        没有这个字段就只说「进行中」，**不编**阶段。
        """
        if name not in _VOICE_KIND:
            return ""
        job_id = voice_job_id(result or "")
        if not job_id:
            return ""
        info = self._voice_pending_jobs.get(job_id)
        if not info:
            return ""
        stage = str(info.get("stage") or "").strip()
        from app.modules.voice.job_control import cancel_path
        if cancel_path(voice_job_path(job_id)).exists():
            stage = "正在取消"
        # 「已经等了多久」由界面按 created 算 —— 服务端不往 stage 里写时间，
        # 否则会和下载进度互相覆盖（实测日志来回抖）。长阶段（分离/音转音）
        # 在 CPU 上要十几分钟，不动的时间显示会让人以为卡死。
        spent = ""
        created = info.get("created")
        try:
            if created:
                mins = (time.time() - float(created)) / 60.0
                if mins >= 1.0 and stage and stage not in ("排队中", "已受理"):
                    spent = "（已 %d 分钟）" % int(mins)
        except (TypeError, ValueError):
            spent = ""
        return ("进行中·%s%s" % (stage, spent)) if stage else "进行中"

    def _check_voice_jobs(self) -> None:
        """看一眼还在跑的合成：跑完了就把结果发进聊天。"""
        if not self._voice_pending_jobs:
            self._voice_job_timer.stop()
            return
        stage_changed = False
        for job_id in list(self._voice_pending_jobs.keys()):
            job = read_voice_job(job_id)
            state = str(job.get("state") or "")
            if not job or state == "pending":
                # 语音 server 要是中途挂了，任务会永远停在 pending ——
                # 到点就如实说超时，别让这个表永远转下去。
                info = self._voice_pending_jobs.get(job_id) or {}
                stage = str(job.get("stage") or "")
                if stage != str(info.get("shown_stage") or ""):
                    # 阶段变了（下载中 → 分离中 → 音转音中）→ 重画一次，
                    # 让「进行中」把阶段带上，主人不用对着一个不动的字猜。
                    info["stage"] = stage
                    info["shown_stage"] = stage
                    self._voice_pending_jobs[job_id] = info
                    stage_changed = True
                if self._voice_job_expired(job_id, job):
                    self._voice_pending_jobs.pop(job_id, None)
                    self._voice_job_failed({"error": "合成超时了，没有结果。"})
                continue
            self._voice_pending_jobs.pop(job_id, None)
            from app.modules.voice.job_control import cancel_path
            if (job_id in getattr(self, "_voice_cancelled_jobs", set())
                    or cancel_path(voice_job_path(job_id)).exists()):
                job = dict(job, state="cancelled", error="任务已取消")
                state = "cancelled"
            if state == "done":
                self._voice_job_arrived(job)
            else:
                self._voice_job_failed(job)
        if stage_changed and not self._generating:
            # 只在**阶段真的变了**时重画（流式期间让收尾自己刷新，别抢）
            self._rebuild_chat_view_from_history()
        if not self._voice_pending_jobs:
            self._voice_job_timer.stop()
            # 语音表已经空了：还挂在「等合成」的 run 一条都不许留
            self._settle_leftover_voice_runs()

    def _settle_leftover_voice_runs(self) -> None:
        """监控表空了，可还有 run 挂在「等合成」→ 逐条判死。

        走到这里说明结果永远收不到了（任务文件没了 / 被外部清掉），
        那就如实记 failed，绝不让它一直「进行中」。
        """
        deferred = getattr(self, "_deferred_run_jobs", None) or {}
        for rid in list(deferred.keys()):
            self._end_trace_run("failed", "合成任务已经不在监控里（没收到结果）",
                                rid=rid)

    def _trace_pending_voice(self) -> set:
        """这一轮**自己**发起的、现在还没跑完的语音合成 job id。"""
        mine = set(getattr(self, "_run_voice_jobs", None) or ())
        pending = set(getattr(self, "_voice_pending_jobs", None) or {})
        return mine & pending

    def _end_trace_run(self, status: str, text: str = "", rid=None) -> None:
        """收一条 run（幂等，可重复调用）。

        所有「这一轮结束了」的出口都必须经过这里：收尾永远留一行 debug 日志
        （rid + 最终 status），异常也不许静默吞掉 —— 否则下次还是查不出来。
        """
        target = rid or getattr(self, "_trace_run_id", None)
        if not target:
            return
        ok = False
        if self.trace is None:
            log.debug("trace 收尾跳过 rid=%s status=%s（没有 recorder）", target, status)
        else:
            try:
                self.trace.end_run(target, text or "", status=status)
                ok = True
            except Exception as e:  # noqa: BLE001
                log.warning("trace 收尾失败 rid=%s status=%s：%s", target, status, e)
        log.debug("trace 收尾 rid=%s status=%s 成功=%s", target, status, ok)
        deferred = getattr(self, "_deferred_run_jobs", None)
        if isinstance(deferred, dict):
            deferred.pop(target, None)
        if getattr(self, "_trace_run_id", None) == target:
            self._trace_run_id = None

    def _finish_voice_run(self, status: str, text: str = "") -> None:
        """后台合成有结果了 → 把**等在它上面的那一轮** run 收尾。

        关键：按登记过的 rid（_deferred_run_jobs）收，不按 self._trace_run_id ——
        后者在下一轮开始时就换人了，靠它收尾会收错那一轮，而真正在等合成的
        这一条永远停在「进行中」（主人实测：唱完歌再聊天，两条都挂在进行中）。
        """
        if self.trace is None:
            return
        pending = set(getattr(self, "_voice_pending_jobs", None) or {})
        deferred = getattr(self, "_deferred_run_jobs", None)
        if not isinstance(deferred, dict):
            deferred = self._deferred_run_jobs = {}
        settled = 0
        for rid, jobs in list(deferred.items()):
            if set(jobs or ()) & pending:
                continue                 # 这一轮还有别的合成在跑，再等等
            deferred.pop(rid, None)
            try:
                self.trace.end_run(rid, text or "", status=status)
                settled += 1
                log.debug("trace 合成收尾 rid=%s status=%s", rid, status)
            except Exception as e:  # noqa: BLE001
                log.warning("trace 合成收尾失败 rid=%s status=%s：%s", rid, status, e)
        if settled:
            return
        # 兜底（老路径 / 直接调用）：收当前 rid。**正在生成中的那一轮绝不动**，
        # 否则一个迟到的合成结果会把下一轮按掉。
        rid = getattr(self, "_trace_run_id", None)
        if rid and not getattr(self, "_generating", False):
            self._end_trace_run(status, text, rid=rid)

    @staticmethod
    def _voice_job_recover_minutes() -> float:
        """启动扫描只捞**最近这么多分钟**还在跑的任务（默认 30）。

        配置键 voice.job_recover_minutes；写坏了 / 没写都按 30 分钟。
        """
        try:
            from app.modules.voice.voice import load_voice_settings
            cfg = load_voice_settings() or {}
            minutes = float(cfg.get("job_recover_minutes") or 30.0)
        except Exception:  # noqa: BLE001
            minutes = 30.0
        return max(1.0, min(24.0 * 60.0, minutes))

    def _voice_recover_summary(self, count: int) -> bool:
        """上次没跑完的语音任务：**只**说一句人话，不刷屏。

        一个进程只说一次（关掉聊天窗再打开不重复）；说过就返回 False。
        """
        seen = type(self)._VOICE_RECOVERED_FINGERPRINTS
        if "recover-summary" in seen:
            return False
        seen.add("recover-summary")
        msg = Message(role="system", content=(
            "上次还有 %d 个语音任务没跑完，我没再打扰你。" % int(count)))
        self._voice_arrived.append(msg)
        self._insert_message_before_anchor(msg)
        return True

    def _recover_voice_jobs(self) -> dict:
        """启动时把上一次运行遗留、**还在跑**的合成任务捡回来。

        `_voice_pending_jobs` **只活在内存里** —— 重启一次全丢：任务还在跑的话，
        跑完了聊天窗一句话都不说。但这个入口**不是**「把历史重播一遍」：
        owner 实测早上打开聊天窗，被十几条几小时前（甚至 14 小时前）的
        「合成失败」刷屏，把当时的对话全冲掉了 —— 那是 24 小时窗口、
        而且 done/failed 一并播报的锅。现在的规矩：
          · 只认 state=pending、且 created 在最近 job_recover_minutes（默认 30）
            分钟内的任务，重新纳入监控（最多 _VOICE_RECOVER_MAX_LIVE 个）；
          · done / failed 一律**不播报**：上一次会话里已经说过了，重播就是刷屏；
          · 超窗的 pending 一个任务都不发，最多压成**一句**汇总；
          · 恢复播报总条数上限 = 2 条仍在跑 + 1 条汇总，且不带技术前缀。

        pid / heartbeat / stage / deadline 都是**别人并行加的**可选字段：
        没有也能跑，这里全部 get 取、缺了就走老逻辑。
        _VOICE_RECOVER_ENABLED=False（测试）时直接返回空统计、不扫目录。
        返回一份统计（日志和测试都看它）。
        """
        import json as _json
        stats = {"scanned": 0, "pending": 0, "done": 0, "failed": 0,
                 "expired": 0, "skipped": 0, "summary": 0, "announced": 0}
        if not type(self)._VOICE_RECOVER_ENABLED:
            return stats
        try:
            out_dir, _meta_suffix = _voice_meta_settings()
            paths = (sorted(out_dir.glob("*" + _VOICE_JOB_SUFFIX))
                     if out_dir.is_dir() else [])
        except Exception as e:  # noqa: BLE001
            log.warning("启动扫描合成任务失败（不影响聊天）：%s", e)
            return stats
        window_s = self._voice_job_recover_minutes() * 60.0
        now = time.time()
        live: list = []        # 窗口内还在跑的：真的接着盯
        stale = 0              # 超窗还在 pending 的：只数个数，不吭声
        for path in paths:
            stats["scanned"] += 1
            job_id = path.name[:-len(_VOICE_JOB_SUFFIX)]
            if job_id in self._voice_pending_jobs or job_id in self._voice_recovered:
                continue          # 已经在盯 / 已经处理过 -> 不重复
            try:
                job = _json.loads(path.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                stats["skipped"] += 1
                continue
            if not isinstance(job, dict):
                stats["skipped"] += 1
                continue
            job.setdefault("id", job_id)
            state = str(job.get("state") or "")
            ts = (_job_time_value(job.get("created"))
                  or _job_time_value(job.get("updated")))
            if not ts:
                try:
                    ts = path.stat().st_mtime
                except OSError:
                    ts = now
            if state != "pending":
                # done / failed：上一次会话里已经播过了，重播就是刷屏
                if state == "done":
                    stats["done"] += 1
                elif state == "failed":
                    stats["failed"] += 1
                else:
                    stats["skipped"] += 1      # 认不出的状态不猜，静默跳过
                self._voice_recovered.add(job_id)
                continue
            if (now - ts) > window_s:
                # 早就没人管的老 pending：静默放过（一个任务一条消息都不发）
                stats["expired"] += 1
                stale += 1
                self._voice_recovered.add(job_id)
                continue
            live.append((job_id, job, ts))
        # 窗口内的继续盯，但最多盯回 _VOICE_RECOVER_MAX_LIVE 个
        limit = max(0, int(type(self)._VOICE_RECOVER_MAX_LIVE or 0))
        kept = live[:limit]
        for job_id, job, ts in kept:
            self._voice_pending_jobs[job_id] = {
                "job_id": job_id,
                "tool": str(job.get("tool") or "mcp_voice_sing"),
                "args": "{}",
                "result": "",
                "since": min(ts, now),
                "stage": str(job.get("stage") or ""),
                "shown_stage": "",
                "deadline": _voice_job_deadline(job),
                "recovered": True,
            }
            self._voice_recovered.add(job_id)
            stats["pending"] += 1
        # 没盯回来的（超窗的 + 超出上限的）：最多压成一句汇总
        quiet = stale + max(0, len(live) - len(kept))
        if quiet and self._voice_recover_summary(quiet):
            stats["summary"] = 1
            stats["announced"] += 1
        if self._voice_pending_jobs and not self._voice_job_timer.isActive():
            self._voice_job_timer.start()
        if stats["scanned"]:
            log.info("启动扫描合成任务：%s", stats)
        return stats

    def _voice_job_arrived(self, job: dict) -> None:
        """合成好了 → 往聊天里补一条带语音条的消息（自动出现，不用主人点）。

        只有**这一轮真的在盯**的任务才走到这里（重启恢复不重播历史结果）。
        """
        path = str(job.get("path") or "")
        dur = float(job.get("duration") or 0.0)
        size = int(job.get("size") or 0)
        tool = str(job.get("tool") or "mcp_voice_sing")
        args = str(job.get("args") or "{}")
        if not path or not Path(path).is_file():
            self._voice_job_failed({"error": "合成完了但音频文件不在了：%s" % path})
            return
        # 把产物显示在发起它的消息下面；历史也能由任务号恢复同一条语音。
        # 没有对应消息（启动捡回的任务）时才单独补消息，避免重绘后出现两条。
        job_id = str(job.get("id") or "")
        messages = getattr(self, "_view_history", None)
        if messages is None:
            messages = getattr(self, "history", None) or []
        current = getattr(self, "_current_bot_msg", None)

        def owns_job(msg):
            return any(voice_job_id(t[2]) == job_id for t in msg.tools if len(t) >= 3)

        if job_id:
            # 视图保留的历史可能已经从模型上下文移除。未翻到的页面会在首次排版时读取结果。
            index = len(messages) if current is not None and owns_job(current) else next(
                (i for i in reversed(range(len(messages))) if owns_job(messages[i])), None)
            if index is not None:
                if index >= getattr(self, "_page_start", 0):
                    self._rebuild_chat_view_from_history()
                self._finish_voice_run("success", str(job.get("note") or ""))
                return
        # 结果文本按生产端的约定写（界面靠它解析路径 / 时长 / 体积）
        text = ("语音合成好了（%.1f 秒，%.1f KB）。音频在 %s。"
                % (dur, size / 1024.0, path))
        body = str(job.get("note") or "")
        msg = Message(role="assistant", content=body,
                      tools=[(tool, args, text, "ok")])
        self._voice_arrived.append(msg)
        self._insert_message_before_anchor(msg)
        # 合成到货 → 那一轮从「进行中」变成「成功」
        self._finish_voice_run("success", str(job.get("note") or ""))

    def _insert_message_before_anchor(self, msg: Message) -> None:
        """把一条消息插在**流式占位气泡之前**。

        占位气泡每次重画都会把「anchor → 末尾」整段删掉再重画 ——
        追加在它后面的东西（语音条）会被一起抹掉。
        插在前面、再把 anchor 往后挪，就不会被擦。
        """
        html = self._msg_html(msg)
        anchor = getattr(self, "_streaming_anchor_pos", None)
        cursor = self.chat_view.textCursor()
        if anchor is None:
            cursor.movePosition(QTextCursor.MoveOperation.End)
            self._insert_msg_html(cursor, html, is_user=False)
            cursor.insertBlock()
            return
        cursor.setPosition(anchor)
        start = cursor.position()
        self._insert_msg_html(cursor, html, is_user=False)
        cursor.insertBlock()
        self._streaming_anchor_pos = start + (cursor.position() - start)

    def _voice_job_failed(self, job: dict) -> None:
        """合成失败 → 如实说出来（不装没发生，也不给一个坏掉的语音条）。"""
        err = str(job.get("error") or "不知道是哪一步失败了")
        # 记一笔：这一轮之后模型若在回复里说「搞定了」，由 _honesty_guard_voice_claim 纠正。
        self._last_voice_failure = (str(job.get("id") or ""), err, time.time())
        label = "合成已取消" if job.get("state") == "cancelled" else "合成失败"
        msg = Message(role="system", content="%s：%s" % (label, err))
        self._voice_arrived.append(msg)
        self._insert_message_before_anchor(msg)
        # 合成失败 → 那一轮从「进行中」变成「失败」
        self._finish_voice_run("failed", "合成失败：%s" % err)

    def stop_reading(self):
        # 序号在整个会话内递增。旧线程可以完成缓存，但不能恢复已经停止的播放。
        self._reading_stopped = True
        self._tts_tail = ""
        self._tts_sent_tail = 0
        self._pending_speak.clear()
        self._tts_seq_drain = self._tts_seq_next
        self._tts_prepare_inflight = 0
        if hasattr(self.tts, "interrupt"):
            self.tts.interrupt()
        self._stop_voice_playback()
        if self._finalize_pending and not self._user_stopped:
            self._finalize_reply()

    def _voice_auto_read_enabled(self) -> bool:
        """自动朗读开关（默认**关**）。

        语音改成「桌宠**自己决定**要不要发」（走 MCP 工具 mcp_voice_speak / mcp_voice_sing），
        所以这里默认**不**再逐句朗读每条回复。开关在 companion_config.yaml 的
        voice.auto_read（默认 false）——改成 true 就恢复原来的逐句朗读。

        读的是 app/modules/voice/voice.py 的 load_voice_settings：按 yaml 的 mtime 缓存，
        主人改完 yaml 自动生效，不用重启桌宠。读不到就按「关」处理（宁可安静，
        也不要对着每句话聒噪）。
        """
        try:
            from app.modules.voice.voice import load_voice_settings
            return bool((load_voice_settings() or {}).get("auto_read", False))
        except Exception:  # noqa: BLE001
            return False

    def _tts_drain_sentences(self, accumulated: str) -> None:
        """逐句准备 TTS：累积内容里每出现句末标点，启动后台 QThread 调 tts.prepare(句子)。

        prepare 完成后 emit sentence_ready(text) → 主线程才在 chat_view 渲染该句 +
        调 tts.speak(text) 让 worker 立即播放（缓存命中）。

        关键设计：流式期间 chat_view 不显示句子（保持「准备语音…」占位），声音准
        备好后**一起**出现——实现「文字与语音同步」。

        为什么用 _tts_sent_tail 字符偏移而不依赖 startswith：累积是 sanitize_text 输
        出，可能跳变（修整段落 / 剥离 think 标签），前缀匹配会失效。
        """
        if (getattr(self, "_reading_stopped", False) or not self.char_cfg.tts_enabled
                or self.tts is None or getattr(self, "silent_mode", False)):
            return
        # 默认不朗读：语音改成桌宠自己决定要不要发（voice.auto_read，默认 false）
        if not (getattr(self, "_read_voice_turn", False) or self._voice_auto_read_enabled()):
            return
        sent_tail = getattr(self, "_tts_sent_tail", 0)
        if sent_tail > len(accumulated):
            sent_tail = 0
        scan = accumulated[sent_tail:]
        last_end = 0
        for m in self._TTS_SENT_END.finditer(scan):
            sentence = scan[last_end:m.end()].strip()
            last_end = m.end()
            if sentence:
                self._launch_sentence_prepare(sentence)
        self._tts_sent_tail = sent_tail + last_end
        # 保留无句末标点的尾部；_on_done 时 _flush_tts_tail_to_prepare 会
        # 为它启动 prepare（否则尾部丢失 → 只能靠 reply_ready 整段补播 → 重复播报）
        self._tts_tail = scan[last_end:]

    def _launch_sentence_prepare(self, sentence: str) -> None:
        """为单句启动后台 QThread 调 tts.prepare(sentence)，完成后 emit (seq, sentence)
        给 _on_sentence_ready 入队。"""
        from app.core.qt.qt_compat import QThread, Signal

        seq = self._tts_seq_next
        self._tts_seq_next += 1

        class _PrepareWorker(QThread):
            done = Signal(int, str)

            def __init__(self, tts_obj, seq_id, txt):
                super().__init__()
                self.tts_obj = tts_obj
                self.seq_id = seq_id
                self.txt = txt

            def run(self):
                try:
                    self.tts_obj.prepare(self.txt)
                except Exception:  # noqa: BLE001
                    log.exception("TTS.prepare 异常: %r", self.txt[:60])
                self.done.emit(self.seq_id, self.txt)

        w = _PrepareWorker(self.tts, seq, sentence)
        w.done.connect(self._on_sentence_ready)
        # 保留引用防 GC，等线程结束自动清理
        self._sentence_workers.append(w)
        w.finished.connect(lambda ww=w: self._sentence_workers.remove(ww))
        self._tts_prepare_inflight += 1
        w.start()

    def _on_sentence_ready(self, seq: int, sentence: str) -> None:
        """单句 TTS prepare 完成:把该句入队等按序播放。"""
        if seq < self._tts_seq_drain or getattr(self, "_reading_stopped", False):
            return
        self._committed_text = (self._committed_text or "") + sentence
        self._pending_speak[seq] = sentence
        self._drain_speak_queue()
        self._tts_prepare_inflight = max(0, self._tts_prepare_inflight - 1)
        # 最后一个 prepare 回来了 → 收尾（若之前被延后）
        if self._finalize_pending and self._tts_prepare_inflight <= 0:
            self._finalize_reply()

    def _drain_speak_queue(self) -> None:
        """按 _seq 顺序把 _pending_speak 里「连续编号」的句子依次 speak。

        任意句子准备完成就调用一次;只在编号严格连续时才继续消费,
        缺号时不消费(等缺失的更早句子 prepare 完)。
        """
        while self._tts_seq_drain in self._pending_speak:
            sentence = self._pending_speak.pop(self._tts_seq_drain)
            self._tts_seq_drain += 1
            try:
                self.tts.speak(sentence)
            except Exception:  # noqa: BLE001
                log.exception("TTS.speak 入队失败: %r", sentence[:60])

    def _flush_tts_tail_to_prepare(self) -> None:
        """_on_done 时把最后一段无句末标点的尾部启动 prepare（之前只是送 speak）。

        注意：每 chunk 的 _tts_drain_sentences 已启动句子的 prepare worker。
        如果 _tts_tail 还有内容（最后一段无句末标点），这里启动它的 prepare。
        """
        tail = (self._tts_tail or "").strip()
        if (tail and self.char_cfg.tts_enabled and self.tts is not None
                and (getattr(self, "_read_voice_turn", False) or self._voice_auto_read_enabled())
                and not getattr(self, "_reading_stopped", False) and not getattr(self, "silent_mode", False)):
            self._launch_sentence_prepare(tail)
        # 重置（避免下次会话污染）
        self._tts_tail = ""
        self._tts_sent_tail = 0

    def _wait_all_sentence_workers(self, timeout_s: float = 120.0) -> None:
        """等所有 sentence prepare 完成 —— 但**不阻塞主线程**。

        原来的实现在这里用 processEvents()+sleep 自旋,最长卡 120 秒:
        桌宠动画 / 气泡 / 托盘 / 输入框全部冻住（而且 processEvents 会重入
        事件循环,让 _on_chunk 插进 _on_done 执行途中）。

        现在改成：
          - 没有 prepare 在跑 → 立刻收尾（和原来一样）
          - 还有 prepare 在跑 → 记下待收尾状态,等最后一个 prepare 回来
            （_on_sentence_ready）时再收尾,「文字等语音」的观感不变
          - 同时挂 watchdog：prepare 永远不回来时也能收尾（对应原来的超时放弃）
        """
        if self._tts_prepare_inflight <= 0:
            self._finalize_reply()
            return
        self._finalize_pending = True
        self._finalize_watchdog.start(int(max(1.0, timeout_s) * 1000))

    def _on_finalize_watchdog(self) -> None:
        """watchdog：prepare 迟迟不回来 → 放弃等待,照常收尾。"""
        if not self._finalize_pending:
            return
        log.warning("TTS prepare 超时（%d 个 worker 未完成），放弃等待",
                    self._tts_prepare_inflight)
        self._finalize_reply()
