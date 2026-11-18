"""通过本机 TLS 服务验证标准库的邮件协议交互。"""
import ipaddress
import socket
import socketserver
import ssl
import sys
import threading
import uuid
from datetime import datetime, timedelta, timezone
from email import policy
from email.parser import BytesParser

import pytest
pytest.importorskip("cryptography", reason="本机 TLS 协议验收需要 cryptography 生成临时证书")
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from app.modules.mail.service import MailService
from app.modules.notifications.repository import NotificationStore
from tests.support.mail import mail_bytes, wait_sent

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="邮箱账户使用 Windows DPAPI")


@pytest.fixture
def tls_mailbox(tmp_path, monkeypatch):
    monkeypatch.setattr(socket, "getfqdn", lambda *args: "localhost")
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Local mail test")])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=1)).not_valid_after(now + timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), False)
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), True).sign(key, hashes.SHA256()))
    cert_path, key_path = tmp_path / "test-ca.pem", tmp_path / "test-key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    server_tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_tls.load_cert_chain(cert_path, key_path)
    create_context = ssl.create_default_context
    monkeypatch.setattr(ssl, "create_default_context", lambda: create_context(cafile=str(cert_path)))
    state = {"messages": {1: mail_bytes()}, "delivered": [], "imap_ops": [], "smtp_ops": []}

    class Server(socketserver.ThreadingTCPServer):
        daemon_threads = True
        allow_reuse_address = True

        def handle_error(self, *args):
            pass

    class Imap(socketserver.StreamRequestHandler):
        def setup(self):
            self.request = server_tls.wrap_socket(self.request, server_side=True)
            super().setup()

        def handle(self):
            self.wfile.write(b"* OK local IMAP ready\r\n")
            while line := self.rfile.readline():
                tag, op, *args = line.decode().strip().split(" ", 2)
                op = op.upper()
                state["imap_ops"].append(op)
                response = b""
                if op == "CAPABILITY":
                    response = b"* CAPABILITY IMAP4rev1\r\n"
                elif op == "EXAMINE":
                    response = b"* 1 EXISTS\r\n* OK [UIDVALIDITY 7] stable\r\n"
                elif op == "UID":
                    fields = args[0].split(" ", 2)
                    if fields[0].upper() == "SEARCH":
                        response = b"* SEARCH " + b" ".join(str(i).encode() for i in state["messages"]) + b"\r\n"
                    else:
                        uid = int(fields[1])
                        raw = state["messages"][uid]
                        if "RFC822.SIZE" in fields[2]:
                            response = f"* 1 FETCH (UID {uid} RFC822.SIZE {len(raw)})\r\n".encode()
                        else:
                            if "HEADER" in fields[2]:
                                raw = raw.split(b"\n\n", 1)[0] + b"\n\n"
                            response = f"* 1 FETCH (UID {uid} FLAGS () BODY[] {{{len(raw)}}}\r\n".encode() + raw + b")\r\n"
                elif op == "LOGOUT":
                    self.wfile.write(b"* BYE done\r\n" + tag.encode() + b" OK logout\r\n")
                    return
                elif op != "LOGIN":
                    self.wfile.write(tag.encode() + b" BAD unsupported\r\n")
                    continue
                self.wfile.write(response + tag.encode() + b" OK complete\r\n")

    class Smtp(socketserver.StreamRequestHandler):
        def setup(self):
            if not getattr(self.server, "starttls", False):
                self.request = server_tls.wrap_socket(self.request, server_side=True)
            super().setup()

        def handle(self):
            self.wfile.write(b"220 localhost local SMTP\r\n")
            while line := self.rfile.readline():
                op = line.split(b" ", 1)[0].strip().upper()
                state["smtp_ops"].append(op)
                if op in {b"EHLO", b"HELO"}:
                    self.wfile.write(b"250-localhost\r\n250-STARTTLS\r\n250 AUTH PLAIN\r\n")
                elif op == b"STARTTLS":
                    self.wfile.write(b"220 begin TLS\r\n")
                    self.wfile.flush()
                    self.connection = server_tls.wrap_socket(self.connection, server_side=True)
                    self.rfile = self.connection.makefile("rb")
                    self.wfile = self.connection.makefile("wb", buffering=0)
                elif op == b"AUTH":
                    self.wfile.write(b"235 authenticated\r\n")
                elif op == b"DATA":
                    self.wfile.write(b"354 enter content\r\n")
                    chunks = []
                    while (part := self.rfile.readline()) not in {b".\r\n", b""}:
                        chunks.append(part[1:] if part.startswith(b"..") else part)
                    state["delivered"].append(b"".join(chunks))
                    self.wfile.write(b"250 accepted\r\n")
                elif op == b"QUIT":
                    self.wfile.write(b"221 bye\r\n")
                    return
                else:
                    self.wfile.write(b"250 OK\r\n")

    servers = []
    def serve(handler, *, starttls=False):
        server = Server(("127.0.0.1", 0), handler)
        server.starttls = starttls
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return server.server_address[1]

    service = MailService(tmp_path, NotificationStore(tmp_path / "notifications.db"))
    config = {"provider": "custom", "address": "pet@example.com", "password": "local-only",
              "imap_host": "127.0.0.1", "imap_port": serve(Imap),
              "smtp_host": "127.0.0.1", "smtp_port": serve(Smtp), "smtp_tls": "ssl"}
    service.save(config)
    yield service, state, config, lambda: serve(Smtp, starttls=True), create_context
    service.stop()
    for server in servers:
        server.shutdown()
        server.server_close()


def test_tls_login_sync_read_reply_and_idempotent_send(tls_mailbox):
    service, state, _, _, _ = tls_mailbox
    assert service.test()["ok"] and not state["delivered"]
    service.sync()
    assert not service.status()["error"]
    state["messages"][2] = mail_bytes("新邮件", "本地 TLS 正文", attachment=True)
    service.sync()
    assert service.list()["total"] == 2
    item = service.message(service.list()["items"][0]["id"])
    assert "本地 TLS 正文" in item["body"]
    assert service.file(item["id"], item["attachments"][0]["index"]) == ("文件.txt", b"example")
    request = {"request_id": str(uuid.uuid4()), "recipient": "friend@example.com", "subject": "Re: 新邮件", "body": "TLS 回复", "reply_id": item["id"]}
    service.send(request)
    assert wait_sent(service, request["request_id"])["state"] == "sent"
    service.send(request)
    assert len(state["delivered"]) == 1
    message = BytesParser(policy=policy.default).parsebytes(state["delivered"][0])
    assert message["In-Reply-To"] == "<original@example.com>"
    assert "TLS 回复" in message.get_content()
    assert "EXAMINE" in state["imap_ops"] and "SELECT" not in state["imap_ops"]
    assert service.notifications.list(category="email")["total"] == 2


def test_real_starttls_and_untrusted_certificate_rejection(tls_mailbox, monkeypatch):
    service, state, config, serve_starttls, create_context = tls_mailbox
    config.update(smtp_port=serve_starttls(), smtp_tls="starttls")
    service.save(config)
    service.test()
    assert state["smtp_ops"].index(b"STARTTLS") < state["smtp_ops"].index(b"AUTH")
    monkeypatch.setattr(ssl, "create_default_context", create_context)
    count = state["smtp_ops"].count(b"AUTH")
    with pytest.raises(ssl.SSLCertVerificationError):
        service.smtp(service.status()["account"], "local-only")
    assert state["smtp_ops"].count(b"AUTH") == count
