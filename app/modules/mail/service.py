"""单账户 IMAP 收件、SMTP 发信和本地缓存。"""
from __future__ import annotations

import hashlib
import imaplib
import json
import logging
import re
import smtplib
import sqlite3
import ssl
import threading
import time
from contextlib import contextmanager
from email.message import EmailMessage
from email.policy import SMTP
from email.utils import formatdate, make_msgid
from pathlib import Path

from filelock import FileLock, Timeout

from app.modules.mail.content import MAX_MESSAGE_BYTES, address, attachment, header, parse_message, reply_target
from app.modules.mail.secret import protect

log = logging.getLogger(__name__)

PRESETS = {
    "qq": {"imap_host": "imap.qq.com", "imap_port": 993, "smtp_host": "smtp.qq.com", "smtp_port": 465, "smtp_tls": "ssl"},
    "163": {"imap_host": "imap.163.com", "imap_port": 993, "smtp_host": "smtp.163.com", "smtp_port": 465, "smtp_tls": "ssl"},
}


def configuration(payload):
    provider = str(payload.get("provider") or "custom")
    if provider not in {*PRESETS, "custom"}:
        raise ValueError("不支持的邮箱服务商")
    result = {"provider": provider, "address": address(payload.get("address", ""))}
    source = PRESETS.get(provider, payload)
    for kind in ("imap", "smtp"):
        host = str(source.get(kind + "_host") or "").strip()
        if not re.fullmatch(r"[a-zA-Z0-9.-]{1,253}", host) or host.startswith("-"):
            raise ValueError("服务器地址只能填写主机名，不包含协议或路径")
        try:
            port = int(source.get(kind + "_port", 993 if kind == "imap" else 465))
        except (ValueError, TypeError) as exc:
            raise ValueError("服务器端口无效") from exc
        if not 1 <= port <= 65535:
            raise ValueError("服务器端口无效")
        result[kind + "_host"], result[kind + "_port"] = host, port
    result["smtp_tls"] = source.get("smtp_tls", "ssl")
    if result["smtp_tls"] not in {"ssl", "starttls"}:
        raise ValueError("发信服务器必须使用 SSL/TLS 或 STARTTLS")
    identity = ":".join(str(result[k]) for k in ("address", "imap_host", "imap_port", "smtp_host", "smtp_port"))
    result["id"] = hashlib.sha256(identity.encode()).hexdigest()[:24]
    return result


class MailService:
    def __init__(self, data_dir: Path, notifications):
        self.path = Path(data_dir) / "mail.db"
        self.notifications = notifications
        self._sync_lock = threading.Lock()
        self._send_lock = threading.Lock()
        self._config_lock = threading.RLock()
        self._stop = threading.Event()
        self._thread = None
        self._syncing = False
        self._error = ""
        self._last_sync = 0
        self._schema_lock = threading.Lock()
        self._schema_ready = False

    @contextmanager
    def connection(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=5)
        conn.row_factory = sqlite3.Row
        try:
            with self._schema_lock:
                if not self._schema_ready:
                    self._initialize(conn)
                    self._schema_ready = True
            with conn:
                yield conn
        finally:
            conn.close()

    @staticmethod
    def _initialize(conn):
        with conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS account (slot INTEGER PRIMARY KEY, config TEXT, secret BLOB,
                    validity TEXT DEFAULT '', cursor INTEGER DEFAULT 0, initialized INTEGER DEFAULT 0);
                CREATE TABLE IF NOT EXISTS messages (id TEXT PRIMARY KEY, account TEXT, validity TEXT, uid INTEGER,
                    metadata TEXT, raw BLOB, read_at REAL, received REAL);
                CREATE INDEX IF NOT EXISTS mail_recent ON messages(account,received DESC);
                CREATE TABLE IF NOT EXISTS outbox (id TEXT PRIMARY KEY, account TEXT, recipient TEXT, subject TEXT,
                    body TEXT, reply_id TEXT, state TEXT, error TEXT, created REAL, message_id TEXT);
                CREATE TABLE IF NOT EXISTS mail_notification_pending (message_id TEXT PRIMARY KEY);
            """)
            # 串行化跨进程迁移，并让新增列和回填作为一个事务提交。
            conn.execute("BEGIN IMMEDIATE")
            for table in ("messages", "outbox"):
                columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
                if "subject_search" not in columns:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN subject_search TEXT NOT NULL DEFAULT ''")
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN sender_search TEXT NOT NULL DEFAULT ''")
                    last = 0
                    while True:
                        batch = conn.execute(f"SELECT rowid,* FROM {table} WHERE rowid>? ORDER BY rowid LIMIT 200", (last,)).fetchall()
                        if not batch:
                            break
                        for row in batch:
                            metadata = json.loads(row["metadata"]) if table == "messages" else row
                            subject = metadata["subject"].casefold()
                            sender = (metadata["sender"] if table == "messages" else row["recipient"]).casefold()
                            conn.execute(f"UPDATE {table} SET subject_search=?,sender_search=? WHERE rowid=?", (subject, sender, row["rowid"]))
                        last = batch[-1]["rowid"]

    def account(self):
        with self.connection() as conn:
            row = conn.execute("SELECT * FROM account WHERE slot=1").fetchone()
            return dict(row) if row else None

    def status(self):
        row = self.account()
        config = json.loads(row["config"]) if row else None
        return {"configured": bool(row), "account": config, "syncing": self._syncing,
                "error": self._error, "last_sync": self._last_sync, "presets": PRESETS}

    def _claim_outbox(self):
        # 控制台与桌宠进程共用邮箱。发信线程在写入最终状态后释放跨进程锁。
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock = FileLock(str(self.path) + ".send.lock", thread_local=False)
        try:
            lock.acquire(timeout=0)
        except Timeout:
            raise ValueError("邮箱正在同步或发信，请稍后修改连接") from None
        return lock

    @contextmanager
    def _edit_account(self):
        with self._config_lock:
            lock = self._claim_outbox()
            try:
                yield
            finally:
                lock.release()

    def save(self, payload):
        config = configuration(payload)
        secret = str(payload.get("password") or "")
        if any(c in secret for c in "\r\n\x00") or len(secret) > 2048:
            raise ValueError("授权码格式无效")
        with self._edit_account():
            old = self.account()
            same = old and json.loads(old["config"])["id"] == config["id"]
            if not secret and not same:
                raise ValueError("请输入邮箱服务商生成的客户端授权码")
            encrypted = protect(secret.encode()) if secret else old["secret"]
            if self._syncing or self._send_lock.locked():
                raise ValueError("邮箱正在同步或发信，请稍后修改连接")
            with self.connection() as conn:
                if same:
                    conn.execute("UPDATE account SET config=?,secret=? WHERE slot=1", (json.dumps(config), encrypted))
                else:
                    conn.execute("DELETE FROM messages")
                    conn.execute("DELETE FROM mail_notification_pending")
                    conn.execute("DELETE FROM outbox")
                    conn.execute("INSERT OR REPLACE INTO account(slot,config,secret) VALUES(1,?,?)",
                                 (json.dumps(config), encrypted))
            if not same:
                self.notifications.clear_category("email")
            self._error = ""
            self._last_sync = 0 if not same else self._last_sync
        return self.status()

    def disconnect(self):
        with self._edit_account():
            if self._syncing or self._send_lock.locked():
                raise ValueError("邮箱正在同步或发信，请稍后断开")
            with self.connection() as conn:
                conn.execute("DELETE FROM account")
                conn.execute("DELETE FROM messages")
                conn.execute("DELETE FROM mail_notification_pending")
                conn.execute("DELETE FROM outbox")
            self.notifications.clear_category("email")
            self._error = ""
            self._last_sync = 0

    def credentials(self):
        row = self.account()
        if not row:
            raise ValueError("请先连接邮箱")
        config = json.loads(row["config"])
        return config, protect(row["secret"], decrypt=True).decode(), row

    def imap(self, config, password):
        client = imaplib.IMAP4_SSL(config["imap_host"], config["imap_port"],
                                  ssl_context=ssl.create_default_context(), timeout=12)
        try:
            client.login(config["address"], password)
            # 网易要求客户端报告身份；QQ 及自定义服务不需要该扩展。
            if config["provider"] == "163" and b"ID" in {c.upper() if isinstance(c, bytes) else c.upper().encode() for c in client.capabilities}:
                if "ID" not in imaplib.Commands:
                    imaplib.Commands["ID"] = ("AUTH", "SELECTED")
                client._simple_command("ID", '("name" "DesktopPet" "version" "1.0")')
            status, _ = client.select("INBOX", readonly=True)
            if status != "OK":
                raise ValueError("无法打开收件箱，请检查 IMAP 是否已启用")
            return client
        except Exception:
            self.logout(client)
            raise

    @staticmethod
    def logout(client):
        try:
            client.logout()
        except Exception:
            pass

    def smtp(self, config, password):
        context = ssl.create_default_context()
        if config["smtp_tls"] == "ssl":
            client = smtplib.SMTP_SSL(config["smtp_host"], config["smtp_port"], timeout=15, context=context)
        else:
            client = smtplib.SMTP(config["smtp_host"], config["smtp_port"], timeout=15)
        try:
            client.ehlo()
            if config["smtp_tls"] == "starttls":
                client.starttls(context=context)
                client.ehlo()
            client.login(config["address"], password)
            return client
        except Exception:
            client.close()
            raise

    def test(self):
        config, password, _ = self.credentials()
        client = self.imap(config, password)
        self.logout(client)
        client = self.smtp(config, password)
        client.close()
        return {"ok": True, "message": "收件与发信登录均成功，未发送邮件"}

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        try:
            with self._edit_account(), self.connection() as conn:
                conn.execute("UPDATE outbox SET state='unknown',error='程序在发信时退出，请先核对已发送邮件' WHERE state='sending'")
        except ValueError:
            pass  # 另一个进程仍在发信。

        def loop():
            while not self._stop.wait(60):
                if self.account():
                    self.sync()
        self._thread = threading.Thread(target=loop, daemon=True, name="mail-sync")
        self._thread.start()

    def stop(self):
        self._stop.set()

    def request_sync(self):
        if not self.account():
            raise ValueError("请先连接邮箱")
        threading.Thread(target=self.sync, daemon=True, name="mail-refresh").start()
        return {"ok": True, "message": "正在同步邮箱"}

    def sync(self):
        if not self._sync_lock.acquire(blocking=False):
            return
        client = None
        with self._config_lock:
            self._syncing = True
        try:
            self.flush_notifications()
            config, password, account = self.credentials()
            client = self.imap(config, password)
            _, response = client.response("UIDVALIDITY")
            validity = (response[0] or b"0").decode() if response else "0"
            fresh = validity != account["validity"] or not account["initialized"]
            status, data = client.uid("search", None, "ALL" if fresh else "UID " + str(account["cursor"] + 1) + ":*")
            if status != "OK":
                raise ValueError("收件箱同步失败，请稍后重试")
            uids = [int(u) for u in (data[0] or b"").split()]
            uids = uids[-50:] if fresh else sorted(u for u in uids if u > account["cursor"])[:50]
            cursor = 0 if fresh else account["cursor"]
            deadline = time.monotonic() + 45
            for uid in uids:
                if self._stop.is_set() or time.monotonic() > deadline:
                    break
                status, data = client.uid("fetch", str(uid), "(FLAGS BODY.PEEK[HEADER])")
                if status != "OK":
                    raise ValueError("邮件摘要下载失败")
                entries = [part for part in data if isinstance(part, tuple)]
                if not entries:
                    cursor = uid
                    continue
                metadata = parse_message(entries[0][1])
                seen = b"\\Seen" in entries[0][0]
                message_id = config["id"] + ":" + validity + ":" + str(uid)
                now = time.time()
                with self.connection() as conn:
                    inserted = conn.execute("INSERT OR IGNORE INTO messages(id,account,validity,uid,metadata,raw,read_at,received,subject_search,sender_search) VALUES(?,?,?,?,?,NULL,?,?,?,?)",
                        (message_id, config["id"], validity, uid, json.dumps(metadata), now if seen else None, now,
                         metadata["subject"].casefold(), metadata["sender"].casefold())).rowcount
                    if inserted and not fresh and not seen:
                        conn.execute("INSERT OR IGNORE INTO mail_notification_pending VALUES(?)", (message_id,))
                cursor = uid
            with self.connection() as conn:
                if fresh:
                    conn.execute("DELETE FROM messages WHERE account=? AND validity!=?", (config["id"], validity))
                conn.execute("UPDATE account SET validity=?,cursor=?,initialized=1 WHERE slot=1", (validity, cursor))
            self._last_sync, self._error = time.time(), ""
            self.flush_notifications()
        except Exception as exc:
            self._error = self.error(exc)
        finally:
            if client:
                self.logout(client)
            self._syncing = False
            self._sync_lock.release()

    def flush_notifications(self):
        """持久化 outbox；固定通知 key 允许提交后崩溃时安全重试。"""
        with self.connection() as conn:
            conn.execute("DELETE FROM mail_notification_pending WHERE message_id NOT IN (SELECT id FROM messages)")
            rows = conn.execute("SELECT p.message_id,m.metadata,m.read_at FROM mail_notification_pending p JOIN messages m ON m.id=p.message_id LIMIT 100").fetchall()
        for row in rows:
            metadata = json.loads(row["metadata"])
            if row["read_at"] is None:
                self.notifications.publish(metadata["subject"], metadata["sender"], category="email", target="inbox",
                                           source="邮箱", key="mail:" + row["message_id"], metadata={"mail_id": row["message_id"]})
            with self.connection() as conn:
                conn.execute("DELETE FROM mail_notification_pending WHERE message_id=?", (row["message_id"],))

    @staticmethod
    def error(exc):
        if isinstance(exc, (imaplib.IMAP4.error, smtplib.SMTPAuthenticationError)):
            return "邮箱登录失败，请确认 IMAP/SMTP 已启用，并使用客户端授权码"
        if isinstance(exc, ssl.SSLError):
            return "邮箱 TLS 证书验证失败，请检查服务器和系统时间"
        if isinstance(exc, ValueError):
            return str(exc)[:300]
        if isinstance(exc, smtplib.SMTPResponseException):
            return "邮件服务器拒绝请求（代码 " + str(exc.smtp_code) + "）"
        return "邮箱服务暂不可用，请检查网络和服务器设置后重试"

    def list(self, *, folder="inbox", search="", offset=0):
        row = self.account()
        if not row:
            return {"items": [], "total": 0}
        config = json.loads(row["config"])
        offset = max(0, offset)
        with self.connection() as conn:
            if folder == "outbox":
                table, columns, order = "outbox", "id,recipient,subject,state,error,created,message_id", "created DESC,rowid DESC"
            elif folder == "inbox":
                table, columns, order = "messages", "id,metadata,read_at", "received DESC,uid DESC"
            else:
                raise ValueError("无效的邮箱文件夹")
            predicate = "account=?"
            args = (config["id"],)
            if search:
                predicate += " AND (instr(subject_search,?)>0 OR instr(sender_search,?)>0)"
                args += (search.casefold(), search.casefold())
            total = conn.execute(f"SELECT COUNT(*) FROM {table} WHERE " + predicate, args).fetchone()[0]
            records = conn.execute(f"SELECT {columns} FROM {table} WHERE " + predicate + f" ORDER BY {order} LIMIT ? OFFSET ?", (*args, 30, offset)).fetchall()
            if folder == "outbox":
                rows = [dict(r) for r in records]
                for r in rows:
                    r["sender"], r["date"] = r["recipient"], ""
            else:
                rows = [{**json.loads(r["metadata"]), "id": r["id"], "read_at": r["read_at"]}
                        for r in records]
        return {"items": [{k: v for k, v in r.items() if k not in {"body", "body_html", "attachments", "references"}} for r in rows], "total": total}

    def message(self, message_id, *, download=True):
        config, password, _ = self.credentials()
        with self.connection() as conn:
            row = conn.execute("SELECT * FROM messages WHERE id=? AND account=?", (message_id, config["id"])).fetchone()
        if not row:
            raise ValueError("邮件不存在或已切换账户")
        raw = row["raw"]
        if raw is None and download:
            client = self.imap(config, password)
            try:
                _, validity = client.response("UIDVALIDITY")
                if not validity or (validity[0] or b"0").decode() != row["validity"]:
                    raise ValueError("邮箱索引已更新，请重新同步后打开邮件")
                status, data = client.uid("fetch", str(row["uid"]), "(RFC822.SIZE)")
                sizes = re.findall(rb"RFC822.SIZE\s+(\d+)", b" ".join(p for p in data if isinstance(p, bytes)))
                if status != "OK" or not sizes:
                    raise ValueError("无法获取邮件大小，请重新同步")
                if int(sizes[0]) > MAX_MESSAGE_BYTES:
                    raise ValueError("邮件超过 8 MB，请在邮箱网页查看")
                status, data = client.uid("fetch", str(row["uid"]), "(BODY.PEEK[])")
                parts = [p[1] for p in data if isinstance(p, tuple)]
                if status != "OK" or not parts:
                    raise ValueError("正文下载失败，请重新同步")
                raw = parts[0]
                metadata = parse_message(raw)
                with self.connection() as conn:
                    conn.execute("UPDATE messages SET raw=?,metadata=?,subject_search=?,sender_search=? WHERE id=?", (raw, json.dumps(metadata), metadata["subject"].casefold(), metadata["sender"].casefold(), message_id))
            finally:
                self.logout(client)
        return {**(parse_message(raw) if raw else json.loads(row["metadata"])), "id": row["id"], "read_at": row["read_at"], "raw": raw}

    def read(self, message_id):
        config, _, _ = self.credentials()
        with self.connection() as conn:
            conn.execute("UPDATE messages SET read_at=? WHERE id=? AND account=?", (time.time(), message_id, config["id"]))
        self.notifications.update("mail:" + message_id, "read")

    def file(self, message_id, index):
        return attachment(self.message(message_id)["raw"], index)

    def send(self, payload, *, expected_sender=None, expected_account=None, cancelled=None):
        config, password, account = self.credentials()
        if expected_sender is not None and (config["address"] != expected_sender or config["id"] != expected_account):
            raise ValueError("发件邮箱已变化，请重新核对发件人")
        recipient = address(payload.get("recipient", ""))
        subject = str(payload.get("subject") or "").strip()
        body = str(payload.get("body") or "")
        if not subject or len(subject) > 300 or any(c in subject for c in "\r\n\x00"):
            raise ValueError("请填写不超过 300 字的主题")
        if not body.strip() or len(body) > 100000:
            raise ValueError("请填写正文，最多 10 万字")
        request_id = str(payload.get("request_id") or "")
        if not re.fullmatch(r"[a-fA-F0-9-]{32,36}", request_id):
            raise ValueError("发信请求标识无效，请重新打开草稿")
        reply_id = str(payload.get("reply_id") or "")
        def existing_result(existing):
            expected = (config["id"], recipient, subject, body, reply_id)
            if tuple(existing[key] for key in ("account", "recipient", "subject", "body", "reply_id")) != expected:
                raise ValueError("该发送请求已提交，请在发件记录核对后另写一封")
            return {"ok": True, "id": request_id, "state": existing["state"]}

        with self.connection() as conn:
            existing = conn.execute("SELECT * FROM outbox WHERE id=?", (request_id,)).fetchone()
        if existing:
            return existing_result(existing)
        message = EmailMessage(policy=SMTP)
        message["From"] = config["address"]
        message["To"], message["Subject"] = recipient, subject
        message["Date"], message["Message-ID"] = formatdate(localtime=True), make_msgid()
        if reply_id:
            # 聊天回复只需同步时保存的邮件头，不下载正文或附件。
            original = self.message(reply_id, download=expected_sender is None)
            if expected_sender is not None and reply_target(original) != (recipient, subject):
                raise ValueError("收件人或主题与原信不符，请重新查找并确认邮件")
            if original["message_id"]:
                message["In-Reply-To"] = original["message_id"]
                message["References"] = header(original["references"] + " " + original["message_id"], 3500)
        message.set_content(body)
        with self._config_lock:
            if not self._send_lock.acquire(blocking=False):
                raise ValueError("另一封邮件正在发送，请稍候")
            lease = None
            try:
                lease = self._claim_outbox()
                current = self.account()
                if not current or current["config"] != account["config"] or current["secret"] != account["secret"]:
                    raise ValueError("邮箱账户已变化，请重新打开草稿")
                if cancelled and cancelled():
                    raise ValueError("已取消，未发信")
                with self.connection() as conn:
                    existing = conn.execute("SELECT * FROM outbox WHERE id=?", (request_id,)).fetchone()
                    if existing:
                        result = existing_result(existing)
                        lease.release()
                        self._send_lock.release()
                        return result
                    conn.execute("INSERT INTO outbox(id,account,recipient,subject,body,reply_id,state,error,created,message_id,subject_search,sender_search) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                        (request_id, config["id"], recipient, subject, body, reply_id, "sending", "", time.time(), str(message["Message-ID"]), subject.casefold(), recipient.casefold()))
            except Exception:
                if lease:
                    lease.release()
                self._send_lock.release()
                raise

        def run():
            client, attempted = None, False
            try:
                client = self.smtp(config, password)
                if cancelled and cancelled():
                    raise ValueError("已取消，未发信")
                attempted = True
                rejected = client.send_message(message, from_addr=config["address"], to_addrs=[recipient])
                if rejected:
                    raise smtplib.SMTPRecipientsRefused(rejected)
                state, error = "sent", ""
            except (smtplib.SMTPRecipientsRefused, smtplib.SMTPResponseException) as exc:
                state, error = "failed", self.error(exc)
            except Exception as exc:
                state = "unknown" if attempted else "failed"
                error = "服务器接收结果不确定，请先核对已发送邮件，避免重复发送" if attempted else self.error(exc)
            finally:
                if client:
                    try:
                        client.close()
                    except OSError:
                        pass
                try:
                    with self.connection() as conn:
                        conn.execute("UPDATE outbox SET state=?,error=? WHERE id=?", (state, error, request_id))
                    try:
                        self.notifications.publish("邮件已发送" if state == "sent" else "邮件需要处理", subject + ("\n" + error if error else ""),
                                                   category="email", source="发件箱", target="inbox", key="mail-send:" + request_id,
                                                   metadata={"outbox_id": request_id})
                    except Exception:
                        log.warning("邮件发送结果已保存，通知写入失败")
                finally:
                    lease.release()
                    self._send_lock.release()
        try:
            threading.Thread(target=run, daemon=True, name="mail-send").start()
        except RuntimeError:
            lease.release()
            self._send_lock.release()
            with self.connection() as conn:
                conn.execute("UPDATE outbox SET state='failed',error='无法启动发信线程' WHERE id=?", (request_id,))
            raise
        return {"ok": True, "id": request_id, "state": "sending"}

    def sent(self, request_id):
        config, _, _ = self.credentials()
        with self.connection() as conn:
            row = conn.execute("SELECT * FROM outbox WHERE id=? AND account=?", (request_id, config["id"])).fetchone()
            if not row:
                raise ValueError("发件记录不存在")
            return dict(row)
