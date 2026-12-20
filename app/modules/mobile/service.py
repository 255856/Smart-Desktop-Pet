"""手机设备、任务归属和确认。仅桌面端能增加权限或批准配对。"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
from pathlib import Path
import secrets
import sqlite3
import threading
import time
import uuid

from fastapi import HTTPException

from app.agents.runtime.events import current_run_context
from app.agents.runtime.trace import TraceRecorder
from .commands import MOBILE_ACTIONS

log = logging.getLogger(__name__)

GROUPS = {
    "basic": {
        "get_current_time",
        "get_pet_status",
        "calculate",
        "get_weather",
        "system_info",
        "list_reminders",
        "add_reminder",
        "play_animation",
        "feed_self",
    },
    "mail": {"lookup_email", "search_mail", "send_email"},
    "memory": {"recall_memory", "remember_fact"},
    "desktop": {"desktop_control", "open_app"},
    "notes": {"create_file", "read_text_file"},
}
REVIEW = frozenset().union(GROUPS["mail"], GROUPS["desktop"], GROUPS["notes"], {"feed_self", "remember_fact"})
OPTIONS = frozenset(GROUPS) | {"sync", "voice", "mirror"}
APPS = frozenset(
    {
        "计算器",
        "calculator",
        "calc",
        "记事本",
        "notepad",
        "网易云音乐",
        "edge",
        "microsoft edge",
        "chrome",
        "谷歌浏览器",
    }
)


def digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class MobileService:
    def __init__(self, directory: Path, runtime, bridge, origin: str):
        self.origin, self.runtime, self.bridge = origin, runtime, bridge
        self.lock = threading.RLock()
        self.active = True
        self.pair_key = self.pending = None
        self._pair_secret = secrets.token_bytes(32)
        self.reviews = {}
        self._publishing = set()
        self._revisions = {}
        self.notes = directory / "手机便签"
        directory.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(directory / "mobile.db", check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS devices (
                id TEXT PRIMARY KEY, token TEXT UNIQUE NOT NULL, name TEXT, expires INTEGER,
                options TEXT DEFAULT '[]');
            CREATE TABLE IF NOT EXISTS jobs (
                device TEXT NOT NULL, request TEXT NOT NULL, run TEXT UNIQUE, created INTEGER,
                status TEXT, question TEXT, answer TEXT DEFAULT '', last_seq INTEGER DEFAULT 0,
                signature TEXT, PRIMARY KEY(device,request));
            UPDATE jobs SET status='interrupted' WHERE status='running';
        """)
        with self.db:
            self.db.execute("DELETE FROM devices WHERE expires<=?", (time.time(),))
            self.db.execute("DELETE FROM jobs WHERE device NOT IN (SELECT id FROM devices)")
        self.trace = None
        try:
            self.trace = TraceRecorder(directory / "traces.db")
            self.trace.restore_mobile_runs(self.db.execute(
                "SELECT run,question,created,status,answer FROM jobs WHERE question IS NOT NULL ORDER BY rowid"
            ))
        except sqlite3.Error:
            log.exception("手机会话记录暂时不可用")

    def _record(self, action, run, value=""):
        # 使用手机运行编号，和桌面聊天窗口的当前轮次分开。只记工具状态，不记录参数或原始回执。
        if not self.trace:
            return
        try:
            if action == "start":
                self.trace.begin_run(value, mode="mobile", run_id=run)
            elif action == "tool":
                self.trace.record(run, "tool", {
                    "tool_name": value.get("tool_name", ""),
                    "status": value.get("status", "unknown"),
                    "result": value.get("status", "unknown"),
                    "error_code": value.get("error_code", ""),
                })
            else:
                self.trace.end_run(run, value, status=action)
        except sqlite3.Error:
            log.exception("手机会话记录写入失败")

    def revision(self, device):
        with self.lock:
            if device not in self._revisions:
                self._changed(device)
            return self._revisions[device]

    def _changed(self, device):
        self._revisions[device] = uuid.uuid4().hex

    def _device(self, device):
        with self.lock:
            if not self.active:
                raise HTTPException(401, "手机入口已关闭")
            row = self.db.execute(
                "SELECT id,name,options,expires FROM devices WHERE id=? AND expires>?", (device, time.time())
            ).fetchone()
            if not self.active or not row:
                raise HTTPException(401, "设备未配对或授权已撤销")
            return {**dict(row), "options": json.loads(row["options"])}

    def identify(self, token):
        with self.lock:
            if not self.active:
                raise HTTPException(401, "手机入口已关闭")
            row = self.db.execute("SELECT id FROM devices WHERE token=?", (digest(token),)).fetchone()
            if not row:
                if self.pending_code(token):
                    raise HTTPException(425, "请在电脑核对数字并批准")
                raise HTTPException(401, "请先配对")
            return self._device(row["id"])

    def check(self, device, option):
        if option not in self._device(device)["options"]:
            raise HTTPException(403, "请先在电脑上为这台手机启用此权限")

    def pending_code(self, token):
        with self.lock:
            if (
                self.active
                and self.pending
                and self.pending["until"] > time.monotonic()
                and secrets.compare_digest(self.pending["token"], digest(token))
            ):
                return self.pending["code"]
            return None

    def pair(self, key, name, attempt=""):
        with self.lock:
            # 同一次申请在响应丢失后可恢复。二维码本身不能重用，也不能刷新审批时限。
            # 同一次尝试返回相同的 Cookie，避免先发的响应晚到时覆盖有效凭据。
            token = (
                hmac.digest(self._pair_secret, (key + "\0" + attempt).encode(), "sha256").hex()
                if attempt else secrets.token_urlsafe(32)
            )
            if attempt and self.pending_code(token) and self.pending["name"] == name:
                return token, self.pending["code"]
            if (
                not self.active
                or not self.pair_key
                or self.pair_key[1] <= time.monotonic()
                or not secrets.compare_digest(self.pair_key[0], digest(key))
            ):
                raise HTTPException(403, "配对码无效或已用过，请在电脑重新生成")
            self.pair_key = None
            code = f"{secrets.randbelow(1000000):06d}"
            self.pending = dict(
                id=uuid.uuid4().hex, token=digest(token), code=code, name=name, until=time.monotonic() + 120,
            )
            return token, code

    def admin(self, action="status", device="", options=()):
        with self.lock, self.db:
            if self.pending and self.pending["until"] <= time.monotonic():
                self.pending = None
            extra = {}
            if action == "pair":
                import segno

                key = secrets.token_urlsafe(24)
                url = self.origin + "/#pair=" + key
                self.pending = None
                self.pair_key = digest(key), time.monotonic() + 120
                extra = {"key": key, "qr": segno.make(url).png_data_uri(scale=5)}
            elif action in ("approve", "reject"):
                if not self.pending or device != self.pending["id"]:
                    raise ValueError("配对已过期")
                if action == "approve":
                    if options and options != ["sync"]:
                        raise ValueError("配对时只可选择同步聊天")
                    p = self.pending
                    self.db.execute(
                        "INSERT INTO devices(id,token,name,expires,options) VALUES(?,?,?,?,?)",
                        (device, p["token"], p["name"], int(time.time()) + 30 * 86400, json.dumps(options or [])),
                    )
                self.pending = None
            elif action in ("revoke", "permissions"):
                self._device(device)
                if action == "revoke":
                    self.db.execute("DELETE FROM devices WHERE id=?", (device,))
                else:
                    if not isinstance(options, list) or not set(options) <= OPTIONS:
                        raise ValueError("权限选项无效")
                    self.db.execute("UPDATE devices SET options=? WHERE id=?", (json.dumps(options), device))
                self._stop_device(device)
                self._revisions.pop(device, None)
                if action == "revoke":
                    self.db.execute("DELETE FROM jobs WHERE device=?", (device,))
            elif action != "status":
                raise ValueError("未知手机操作")
            devices = [
                self._device(r[0])
                for r in self.db.execute("SELECT id FROM devices WHERE expires>?", (time.time(),))
            ]
            pending = self.pending and {k: self.pending[k] for k in ("id", "code", "name")}
            return dict(ok=True, enabled=True, origin=self.origin, devices=devices, pending=pending, **extra)

    def _stop_device(self, device):
        self._publishing = {source for source in self._publishing if source[0] != device}
        for row in self.db.execute("SELECT run FROM jobs WHERE device=? AND status='running'", (device,)):
            if row[0]:
                self.runtime.cancel(row[0])
                self._record("interrupted", row[0])
        for entry in self.reviews.values():
            if entry["device"] == device:
                entry["done"].set()

    def stop(self):
        with self.lock:
            if not self.active:
                return
            self.active = False
            self.pair_key = self.pending = None
            for row in self.db.execute("SELECT id FROM devices"):
                self._stop_device(row[0])
            with self.db:
                self.db.execute("UPDATE jobs SET status='interrupted' WHERE status='running'")

    def close(self):
        self.stop()
        with self.lock:
            self.db.close()
            if self.trace:
                self.trace.close()

    def has_option(self, device, option):
        try:
            self.check(device, option)
            return True
        except HTTPException:
            return False

    def recent_questions(self, device):
        with self.lock:
            self._device(device)
            return [r[0] for r in self.db.execute(
                "SELECT question FROM jobs WHERE device=? AND status!='running' AND question IS NOT NULL "
                "AND created>=? ORDER BY rowid DESC LIMIT 2", (device, int(time.time()) - 300)
            )]

    def denial(self, device, name, args):
        if name == "desktop_control":
            if not self.has_option(device, "desktop"):
                return "请在电脑「手机连接」为这台设备勾选「桌面操作」并保存授权。"
            steps = args.get("steps") if isinstance(args, dict) else None
            if not isinstance(steps, list) or not 1 <= len(steps) <= 12:
                return "请提供 1 到 12 步桌面操作。"
            for step in steps:
                if not isinstance(step, dict):
                    return "桌面步骤格式不正确。"
                if step.get("action") == "vision" or step.get("vision"):
                    return "手机端不向视觉模型上传窗口截图，请使用本机控件识别。"
                if step.get("action") == "draft" or step.get("send"):
                    return "手机端暂不代发聊天消息，请在电脑核对草稿。"
                if str(step.get("target", "")).strip() == "用户选定":
                    return "手机无法用 F8 手选输入框，请指定具体控件。"
                window = step.get("window")
                if not isinstance(window, str) or window.strip() in ("", "当前窗口", "前台窗口"):
                    return "请指定应用名称或唯一的窗口标题，手机无法确认电脑的当前窗口。"
                if step.get("action") not in MOBILE_ACTIONS:
                    return "手机端不支持该桌面动作。可指定应用搜索、点击、填写或控制网易云音乐。"
            return ""
        if name == "open_app" and self.has_option(device, "desktop"):
            return "手机只能打开计算器、记事本、网易云音乐、Edge 或 Chrome，请使用应用名称。"
        if name in GROUPS["notes"] and self.has_option(device, "notes"):
            return "手机只能在电脑的手机便签目录内读取或新建 txt、md 文件。"
        if name == "remember_fact" and self.has_option(device, "memory"):
            return "手机可以添加记忆，不能替换旧记忆。"
        return "这台设备没有对应的工具权限，请检查电脑「手机连接」中的设备授权。"

    def permits(self, device, name, args):
        try:
            if name == "desktop_control":
                return not self.denial(device, name, args)
            options = self._device(device)["options"]
            if not any(name in GROUPS.get(key, ()) for key in options) or not isinstance(args, dict):
                return False
            if name == "open_app":
                return str(args.get("app_name", "")).strip().lower() in APPS
            if name == "remember_fact":
                return not args.get("supersedes")
            if name in GROUPS["notes"]:
                path = Path(args.get("path", ""))
                return (
                    path.is_absolute()
                    and path.parent == self.notes
                    and path.suffix.lower() in {".txt", ".md"}
                    and ":" not in path.name
                    and not path.is_reserved()
                    and path.resolve().parent == self.notes.resolve()
                    and self.notes.resolve().parent == self.notes.parent.resolve()
                    and not path.is_symlink()
                )
            return True
        except (HTTPException, TypeError, ValueError, OSError, RuntimeError):
            return False

    def confirm(self, device, name, args, timeout=60):
        ctx = current_run_context.get()
        if not ctx or ctx.thread_id != "mobile:" + device or not self.permits(device, name, args):
            return False
        run = ctx.run_id
        display = args
        if name == "desktop_control":
            from app.infra.desktop_plan import MUSIC_ACTIONS, confirmation, current_plan

            plan = current_plan.get()
            if plan and (plan.music or args["steps"][0]["action"] in MUSIC_ACTIONS):
                display = {**args, "操作说明": confirmation(args["steps"], plan.scope, music=plan.music)}
        shown = json.dumps(display, ensure_ascii=False, indent=2)
        if len(shown) > 20000 or any(
            c in shown for c in "\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"
        ):
            return False
        entry = dict(
            device=device,
            run=run,
            id=uuid.uuid4().hex,
            name=name,
            args=shown,
            expires=time.time() + timeout,
            done=threading.Event(),
            approved=False,
        )
        with self.lock:
            if not self.active or self.runtime.is_cancelled(run):
                return False
            self.reviews[entry["id"]] = entry
            self._changed(device)
        try:
            while not entry["done"].wait(0.2):
                if time.time() >= entry["expires"] or self.runtime.is_cancelled(run):
                    return False
            return (
                entry["approved"] and self.permits(device, name, args) and not self.runtime.is_cancelled(run)
            )
        finally:
            with self.lock:
                self.reviews.pop(entry["id"], None)
                self._changed(device)

    def decide(self, device, run, ticket, approve):
        with self.lock:
            self.job(device, run)
            entry = self.reviews.get(ticket)
            if (
                not entry
                or entry["device"] != device
                or entry["run"] != run
                or entry["done"].is_set()
                or entry["expires"] <= time.time()
                or self.runtime.is_cancelled(run)
            ):
                raise HTTPException(409, "本次确认已结束")
            entry["approved"] = approve
            entry["done"].set()

    def job(self, device, run):
        with self.lock:
            self._device(device)
            row = self.db.execute("SELECT * FROM jobs WHERE device=? AND run=?", (device, run)).fetchone()
            if not row:
                raise HTTPException(404, "找不到任务")
            return dict(row)

    def listing(self, device):
        with self.lock:
            self._device(device)
            jobs = self.db.execute(
                "SELECT run,created,status,question,answer,last_seq FROM jobs "
                "WHERE device=? AND question IS NOT NULL ORDER BY rowid DESC LIMIT 20",
                (device,),
            ).fetchall()
            reviews = [
                {k: r[k] for k in ("id", "run", "name", "args", "expires")}
                for r in self.reviews.values()
                if r["device"] == device and not r["done"].is_set()
            ]
            return dict(
                jobs=[dict(r, publishing=(device, r["run"]) in self._publishing) for r in reversed(jobs)],
                reviews=reviews,
                revision=self.revision(device),
            )

    def submit(self, device, request_id, text):
        info = self._device(device)
        sync = "sync" in info["options"]
        history = self.bridge.history() if sync else []
        with self.lock:
            if self._device(device)["options"] != info["options"]:
                raise HTTPException(409, "授权已更新，请重试")
            old = self.db.execute(
                "SELECT run,signature FROM jobs WHERE device=? AND request=?", (device, request_id)
            ).fetchone()
            if old:
                if old["signature"] != digest(text):
                    raise HTTPException(409, "请求标识已使用")
                return old["run"]
            if not sync:
                for job in self.listing(device)["jobs"]:
                    if job["answer"]:
                        history.extend(
                            [
                                dict(role="user", content=job["question"]),
                                dict(role="assistant", content=job["answer"]),
                            ]
                        )
            # 在投递线程前持久化请求，进程中断后也不自动重放。
            self.db.execute(
                "INSERT INTO jobs(device,request,created,status,question,signature) "
                "VALUES (?,?,?,'running',?,?)",
                (device, request_id, int(time.time()), text, digest(text)),
            )
            self.db.commit()

            waiting = "mirror" in info["options"]
            animation = (device, request_id)
            # 控制每次模型请求的上下文大小，较早的完整消息仍可在任务页查看。
            remaining = 32000
            recent = []
            for item in reversed(history):
                if len(item["content"]) > remaining:
                    break
                remaining -= len(item["content"])
                recent.append(item)
            history = list(reversed(recent))
            if history and history[0]["role"] == "assistant":
                history.pop(0)

            def received(event):
                nonlocal waiting
                if event.kind == "tool":
                    with self.lock:
                        if self.active:
                            self._record("tool", event.run_id, event.payload)
                if waiting and event.kind == "text":
                    waiting = False
                    if self.has_option(device, "mirror"):
                        self.bridge.animate(animation, "text")
                if event.kind != "completed":
                    return
                result = self.runtime.get_run(event.run_id)
                source = (device, event.run_id)
                with self.lock:
                    if not self.active:
                        return
                    self._changed(device)
                    updated = self.db.execute(
                        "UPDATE jobs SET status=?,answer=?,last_seq=? WHERE device=? AND request=?",
                        (result["status"], result["text"][:64000], event.payload["seq"], device, request_id),
                    )
                    self.db.execute(
                        "UPDATE jobs SET question=NULL,answer='' WHERE device=? AND rowid NOT IN "
                        "(SELECT rowid FROM jobs WHERE device=? ORDER BY rowid DESC LIMIT 20)",
                        (device, device),
                    )
                    self.db.commit()
                    if updated.rowcount:
                        self._record(result["status"], event.run_id, result["text"][:64000])
                    publish = (
                        sync and bool(result["text"]) and result["status"] != "cancelled"
                        and self.has_option(device, "sync") and not self.runtime.is_cancelled(event.run_id)
                    )
                    if publish:
                        self._publishing.add(source)

                def can_share():
                    with self.lock:
                        return (
                            source in self._publishing and self.has_option(device, "sync")
                            and not self.runtime.is_cancelled(event.run_id)
                        )

                def finished():
                    with self.lock:
                        if source in self._publishing:
                            self._publishing.remove(source)
                            self._changed(device)

                try:
                    if "mirror" in info["options"]:
                        self.bridge.animate(
                            animation,
                            "complete",
                            result["text"] if self.has_option(device, "mirror") else "",
                            event.payload.get("emotion", ""),
                        )
                finally:
                    if publish:
                        try:
                            self.bridge.publish(text, result["text"], can_share, source=source, finished=finished)
                        except Exception:
                            finished()
                            raise

            try:

                def make_agent(thread):
                    if "mirror" in info["options"] and self.has_option(device, "mirror"):
                        self.bridge.animate(animation, "start")
                    return self.bridge.agent(self, device, thread)

                run = self.runtime.submit(
                    "mobile:" + device,
                    text,
                    request_id=request_id,
                    agent_factory=make_agent,
                    history=history,
                    on_event=received,
                )
            except RuntimeError as exc:
                self.db.execute("DELETE FROM jobs WHERE device=? AND request=?", (device, request_id))
                self.db.commit()
                raise HTTPException(409, "桌宠忙，请稍后再试") from exc
            self.db.execute("UPDATE jobs SET run=? WHERE device=? AND request=?", (run, device, request_id))
            self.db.commit()
            self._record("start", run, text)
            self._changed(device)
            return run

    def cancel(self, device, run):
        with self.lock:
            if self.job(device, run)["status"] == "running":
                self.runtime.cancel(run)

    def page(self, device, run, after):
        job = self.job(device, run)
        try:
            result = self.runtime.get_run(run, after)
        except KeyError:
            return [(job["last_seq"], {"type": "completed", "status": job["status"], "text": job["answer"]})]
        except ValueError as exc:
            raise HTTPException(400, "无效的进度位置") from exc
        events = []
        for e in result["events"]:
            p, kind = e["payload"], e["kind"]
            # 不转发思维链、工具原始回执、内部路径或异常详情。
            safe = {"type": "progress"}
            if kind in ("text", "completed"):
                safe = {"type": kind, "text": p.get("text", "")}
                if kind == "completed":
                    safe["status"] = result["status"]
                    safe["text"] = result["text"]
            elif kind in ("tool", "confirmation"):
                safe = {"type": kind, "name": p.get("tool_name", ""), "status": p.get("status", "")}
            events.append((p["seq"], safe))
        if not events and result["status"] != "running":
            events.append((after, dict(type="completed", status=result["status"], text=result["text"])))
        return events
