import json
import smtplib
import sys
import threading
import time
import uuid
from email.message import EmailMessage

import pytest
from fastapi.testclient import TestClient

from app.modules.mail.content import MAX_MESSAGE_BYTES, address, parse_message
from app.modules.mail.service import MailService, configuration
from app.modules.notifications.repository import NotificationStore
from app.modules.console import dashboard

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="邮箱账户使用 Windows DPAPI")


def mail_bytes(subject="你好", body="正文", *, html=False, attachment=False):
    message = EmailMessage()
    message["From"] = "朋友 <friend@example.com>"
    message["To"] = "pet@qq.com"
    message["Subject"] = subject
    message["Message-ID"] = "<original@example.com>"
    message["Reply-To"] = "reply@example.com"
    message.set_content(body, subtype="html" if html else "plain")
    if attachment:
        message.add_attachment(b"example", maintype="application", subtype="octet-stream", filename="../../文件.txt")
    return message.as_bytes()


class Imap:
    def __init__(self):
        self.mails = {1: mail_bytes()}
        self.validity = b"100"
        self.seen = set()
        self.calls = []

    def response(self, name):
        return name, [self.validity]

    def uid(self, operation, *args):
        self.calls.append((operation, args))
        if operation == "search":
            return "OK", [" ".join(map(str, self.mails)).encode()]
        uid, fields = int(args[0]), args[1]
        raw = self.mails[uid]
        if "RFC822.SIZE" in fields:
            return "OK", [f"1 (RFC822.SIZE {len(raw)})".encode()]
        flags = b"\\Seen" if uid in self.seen else b""
        return "OK", [(b"FLAGS (" + flags + b")", raw)]

    def logout(self):
        pass


@pytest.fixture
def mailbox(tmp_path, monkeypatch):
    service = MailService(tmp_path, NotificationStore(tmp_path / "notifications.db"))
    imap = Imap()
    monkeypatch.setattr(service, "imap", lambda *args: imap)
    service.save({"provider": "qq", "address": "pet@qq.com", "password": "local-test-code"})
    return service, imap


def test_mail_list_pages_without_reading_message_blobs(mailbox, monkeypatch):
    import sqlite3
    from contextlib import contextmanager

    service, _ = mailbox
    config, _, _ = service.credentials()
    with service.connection() as conn:
        conn.executemany("INSERT INTO messages(id,account,validity,uid,metadata,raw,read_at,received,subject_search,sender_search) VALUES(?,?,?,?,?,?,?,?,?,?)", [
            (f"list-{i}", config["id"], "100", i, json.dumps({"subject": f"消息 {i}", "sender": "test@example.com"}),
             b"cached MIME and attachments", None, i, f"消息 {i}", "test@example.com") for i in range(67)])
    connect = service.connection

    @contextmanager
    def without_blobs():
        with connect() as conn:
            def authorize(action, table, column, *args):
                return sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_READ and table == "messages" and column == "raw" else sqlite3.SQLITE_OK
            conn.set_authorizer(authorize)
            yield conn

    monkeypatch.setattr(service, "connection", without_blobs)
    first, second = service.list(), service.list(offset=30)
    assert first["total"] == second["total"] == 67
    assert len(first["items"]) == len(second["items"]) == 30
    assert {m["id"] for m in first["items"]}.isdisjoint(m["id"] for m in second["items"])
    assert service.list(search="消息 66")["total"] == 1


def test_notification_failure_retries_after_restart(mailbox, monkeypatch):
    service, imap = mailbox
    service.sync()
    imap.mails[2] = mail_bytes("稍后补发")
    publish = service.notifications.publish

    def fail(*args, **kwargs):
        raise OSError("notification database temporarily unavailable")

    monkeypatch.setattr(service.notifications, "publish", fail)
    service.sync()
    with service.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM mail_notification_pending").fetchone()[0] == 1
    monkeypatch.setattr(service.notifications, "publish", publish)
    restarted = MailService(service.path.parent, service.notifications)
    monkeypatch.setattr(restarted, "imap", lambda *args: imap)
    restarted.sync()
    with restarted.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM mail_notification_pending").fetchone()[0] == 0
    assert service.notifications.list(category="email")["total"] == 1


def test_search_migration_casefolds_existing_messages(tmp_path):
    import sqlite3
    from contextlib import closing
    path = tmp_path / "mail.db"
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("CREATE TABLE messages(id TEXT PRIMARY KEY,account TEXT,validity TEXT,uid INTEGER,metadata TEXT,raw BLOB,read_at REAL,received REAL)")
        conn.execute("INSERT INTO messages VALUES(?,?,?,?,?,?,?,?)", (
            "old", "acct", "1", 1, json.dumps({"subject": "Straße", "sender": "朋友"}), b"body", None, 1))
        conn.commit()
    service = MailService(tmp_path, None)
    with service.connection() as conn:
        row = conn.execute("SELECT subject_search,sender_search FROM messages").fetchone()
    assert tuple(row) == ("strasse", "朋友")


def wait_sent(service, request_id):
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        item = service.sent(request_id)
        if item["state"] != "sending" and not service._send_lock.locked():
            return item
        time.sleep(.01)
    raise AssertionError("发信线程未结束")


def test_config_validation_and_credential_encryption(mailbox):
    service, _ = mailbox
    config = service.status()["account"]
    assert config["imap_host"] == "imap.qq.com" and config["smtp_port"] == 465
    assert "local-test-code" not in json.dumps(service.status())
    assert b"local-test-code" not in service.account()["secret"]
    assert service.credentials()[1] == "local-test-code"
    service.save({"provider": "qq", "address": "pet@qq.com", "password": ""})
    assert service.credentials()[1] == "local-test-code"
    for value in ("bad", "pet@example.com\r\nBcc: x@y.com", "a@", "a@@example.com"):
        with pytest.raises(ValueError):
            address(value)
    with pytest.raises(ValueError):
        configuration({"address": "pet@example.com", "imap_host": "https://example.com"})
    with pytest.raises(ValueError):
        configuration({"address": "pet@example.com", "imap_host": "imap.example.com", "smtp_host": "smtp.example.com", "smtp_tls": "none"})


def test_mime_html_is_text_and_attachment_is_downloadable(mailbox):
    service, imap = mailbox
    imap.mails[1] = mail_bytes(body='<p>你好<img src="https://tracker/x"></p><script>evil()</script>', html=True, attachment=True)
    service.sync()
    mid = service.list()["items"][0]["id"]
    item = service.message(mid)
    assert "你好" in item["body"] and "evil" not in item["body"] and "tracker" not in item["body"]
    assert service.file(mid, item["attachments"][0]["index"]) == ("文件.txt", b"example")
    with pytest.raises(ValueError):
        parse_message(b"x" * (MAX_MESSAGE_BYTES + 1))
    assert all("STORE" not in str(call).upper() for call in imap.calls)


def test_sync_cursor_dedup_notifications_and_local_read(mailbox):
    service, imap = mailbox
    service.sync()
    assert service.list()["total"] == 1
    assert service.notifications.list(category="email")["total"] == 0
    imap.mails[2] = mail_bytes(subject="新来信")
    service.sync()
    service.sync()
    assert service.list()["total"] == 2 and service.notifications.list(category="email")["total"] == 1
    mid = service.list()["items"][0]["id"]
    service.read(mid)
    assert service.message(mid)["read_at"]
    assert service.notifications.list(status="unread")["total"] == 0
    imap.validity = b"200"
    with pytest.raises(ValueError, match="索引已更新"):
        service.message(service.list()["items"][1]["id"])
    service.sync()
    assert all(":200:" in m["id"] for m in service.list()["items"])


def test_send_is_idempotent_and_reply_headers_are_kept(mailbox, monkeypatch):
    service, _ = mailbox
    service.sync()
    mid = service.list()["items"][0]["id"]
    deliveries = []

    class Smtp:
        def send_message(self, message, **kwargs):
            deliveries.append((message, kwargs))
            return {}

        def close(self):
            pass
    monkeypatch.setattr(service, "smtp", lambda *args: Smtp())
    request_id = str(uuid.uuid4())
    payload = {"request_id": request_id, "recipient": "reply@example.com", "subject": "Re: 你好", "body": "谢谢", "reply_id": mid}
    service.send(payload)
    assert wait_sent(service, request_id)["state"] == "sent"
    service.send(payload)
    assert len(deliveries) == 1
    assert deliveries[0][0]["In-Reply-To"] == "<original@example.com>"
    assert "<original@example.com>" in deliveries[0][0]["References"]
    assert deliveries[0][1]["to_addrs"] == ["reply@example.com"]
    with pytest.raises(ValueError, match="该发送请求已提交"):
        service.send({**payload, "body": "修改后的正文"})
    assert len(deliveries) == 1


@pytest.mark.parametrize("failure,state", [(TimeoutError(), "unknown"), (smtplib.SMTPDataError(550, b"rejected"), "failed")])
def test_send_failure_keeps_draft_and_never_retries(mailbox, monkeypatch, failure, state):
    service, _ = mailbox
    delivered = []

    class Smtp:
        def send_message(self, *args, **kwargs):
            delivered.append(True)
            raise failure

        def close(self):
            pass
    monkeypatch.setattr(service, "smtp", lambda *args: Smtp())
    payload = {"request_id": str(uuid.uuid4()), "recipient": "friend@example.com", "subject": "主题", "body": "保留的正文"}
    service.send(payload)
    result = wait_sent(service, payload["request_id"])
    assert result["state"] == state and result["body"] == "保留的正文"
    service.send(payload)
    assert len(delivered) == 1


def test_disconnect_clears_local_only_and_blocks_during_send(mailbox):
    service, imap = mailbox
    service.sync()
    service._send_lock.acquire()
    with pytest.raises(ValueError, match="稍后断开"):
        service.disconnect()
    service._send_lock.release()
    service.disconnect()
    assert not service.status()["configured"] and service.list()["total"] == 0
    assert len(imap.mails) == 1
    assert service.notifications.list(category="email")["total"] == 0


def test_mail_api_same_origin_errors_never_echo_secret(tmp_path, monkeypatch):
    monkeypatch.setattr(dashboard, "_project_root", lambda: tmp_path)
    app = dashboard.create_app(tmp_path / "traces.db")
    with TestClient(app) as client:
        assert not client.get("/api/mail/status").json()["configured"]
        payload = {"provider": "163", "address": "pet@163.com", "password": "test-secret-code"}
        response = client.post("/api/mail/account", json=payload, headers={"Origin": "https://evil.example"})
        assert response.status_code == 403
        response = client.post("/api/mail/account", json=payload)
        assert response.status_code == 200 and "test-secret-code" not in response.text
        monkeypatch.setattr(app.state.mail_service, "test", lambda: (_ for _ in ()).throw(RuntimeError("test-secret-code")))
        response = client.post("/api/mail/test", json={})
        assert response.status_code == 502 and "test-secret-code" not in response.text
        assert client.get("/static/mail.js").status_code == 200
        assert client.get("/api/mail/status").headers["cache-control"] == "no-store"


def test_inflight_request_can_be_checked_without_resending(mailbox, monkeypatch):
    service, _ = mailbox
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    deliveries = []

    class Smtp:
        def send_message(self, message, **kwargs):
            deliveries.append(message)
            entered.set()
            assert release.wait(3)
            return {}

        def close(self):
            finished.set()
    monkeypatch.setattr(service, "smtp", lambda *args: Smtp())
    payload = {"request_id": str(uuid.uuid4()), "recipient": "friend@example.com", "subject": "主题", "body": "正文"}
    try:
        service.send(payload)
        assert entered.wait(2)
        assert service.send(payload)["state"] == "sending"
        with pytest.raises(ValueError, match="正在同步或发信"):
            service.save({"provider": "qq", "address": "other@qq.com", "password": "test"})
        assert len(deliveries) == 1
    finally:
        release.set()
        finished.wait(2)
        wait_sent(service, payload["request_id"])


def test_account_switch_and_restart_cleanup(mailbox):
    service, imap = mailbox
    service.sync()
    imap.mails[2] = mail_bytes("新通知")
    service.sync()
    service.notifications.publish("系统记录", "应当保留")
    with service.connection() as conn:
        conn.execute("INSERT INTO outbox(id,account,recipient,subject,body,reply_id,state,error,created,message_id) VALUES(?,?,?,?,?,?,?,?,?,?)", ("pending", service.status()["account"]["id"], "friend@example.com", "主题", "正文", "", "sending", "", time.time(), "<test@example.com>"))
    service.start()
    try:
        assert service.sent("pending")["state"] == "unknown"
        service.save({"provider": "163", "address": "other@163.com", "password": "test-code"})
        assert service.list()["total"] == 0
        assert service.list(folder="outbox")["total"] == 0
        assert service.notifications.list(category="email")["total"] == 0
        assert service.notifications.list(category="system")["total"] == 1
    finally:
        service.stop()


def test_smtp_starttls_precedes_password_and_checks_certificate(mailbox, monkeypatch):
    service, _ = mailbox
    calls = []

    class Smtp:
        def __init__(self, host, port, timeout):
            calls.append("connect")

        def ehlo(self):
            calls.append("ehlo")

        def starttls(self, *, context):
            assert context.check_hostname
            calls.append("tls")

        def login(self, *args):
            calls.append("login")

        def close(self):
            pass
    monkeypatch.setattr(smtplib, "SMTP", Smtp)
    config = {**service.status()["account"], "smtp_tls": "starttls", "smtp_port": 587}
    service.smtp(config, "test").close()
    assert calls == ["connect", "ehlo", "tls", "ehlo", "login"]
