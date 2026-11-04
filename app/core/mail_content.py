"""邮件地址校验与 MIME 内容提取。"""
from __future__ import annotations

import re
from email import policy
from email.errors import HeaderParseError
from email.headerregistry import Address
from email.parser import BytesParser
from html import unescape
from html.parser import HTMLParser

MAX_MESSAGE_BYTES = 8 * 1024 * 1024


def address(value: str) -> str:
    value = str(value).strip()
    if not value or len(value) > 254 or any(c in value for c in "\r\n\x00"):
        raise ValueError("请输入有效的邮箱地址")
    try:
        parsed = Address(addr_spec=value)
        if not parsed.username or not parsed.domain or "." not in parsed.domain:
            raise ValueError()
        parsed.addr_spec.encode("ascii")
    except (ValueError, IndexError, UnicodeError, HeaderParseError) as exc:
        raise ValueError("请输入完整的邮箱地址，例如 name@qq.com") from exc
    return parsed.addr_spec


def header(value, limit=300):
    return re.sub(r"[\r\n\x00]+", " ", str(value or ""))[:limit]


class MailText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style", "head"}:
            self.skip += 1
        elif tag in {"p", "div", "br", "li", "tr"} and not self.skip:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in {"script", "style", "head"} and self.skip:
            self.skip -= 1

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def text_content(part):
    payload = part.get_payload(decode=True) or b""
    charset = part.get_content_charset() or "utf-8"
    try:
        return payload.decode(charset, errors="replace")
    except LookupError:
        return payload.decode("utf-8", errors="replace")


def parse_message(raw: bytes) -> dict:
    if len(raw) > MAX_MESSAGE_BYTES:
        raise ValueError("邮件超过 8 MB，暂不下载，请在邮箱网页查看")
    message = BytesParser(policy=policy.default).parsebytes(raw)
    attachments, plain, html = [], [], []
    for index, part in enumerate(message.walk()):
        if part.is_multipart():
            continue
        filename = part.get_filename()
        if filename or part.get_content_disposition() == "attachment":
            content = part.get_payload(decode=True) or b""
            attachments.append({"index": index, "name": header(filename or "附件", 180),
                                "size": len(content)})
        elif part.get_content_type() == "text/plain":
            plain.append(text_content(part))
        elif part.get_content_type() == "text/html":
            html.append(text_content(part))
    if plain:
        body = "\n".join(plain)
    else:
        parser = MailText()
        parser.feed("\n".join(html))
        body = unescape("".join(parser.parts))
    return {"subject": header(message.get("subject")) or "（无主题）",
            "sender": header(message.get("from")), "to": header(message.get("to"), 2000),
            "date": header(message.get("date")), "message_id": header(message.get("message-id"), 500),
            "reply_to": header(message.get("reply-to"), 500),
            "references": header(message.get("references"), 3000),
            "body": body[:300000], "attachments": attachments}


def attachment(raw: bytes, index: int):
    message = BytesParser(policy=policy.default).parsebytes(raw)
    for i, part in enumerate(message.walk()):
        if i == index and (part.get_filename() or part.get_content_disposition() == "attachment"):
            name = header(part.get_filename() or "附件", 180).replace("\\", "/").split("/")[-1]
            return name or "附件", part.get_payload(decode=True) or b""
    raise ValueError("附件不存在")
