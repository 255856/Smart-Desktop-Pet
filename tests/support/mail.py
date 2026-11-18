"""多组测试共用的假数据与控件。"""
from email.message import EmailMessage
import time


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


def wait_sent(service, request_id):
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        item = service.sent(request_id)
        if item["state"] != "sending" and not service._send_lock.locked():
            return item
        time.sleep(.01)
    raise AssertionError("发信线程未结束")
