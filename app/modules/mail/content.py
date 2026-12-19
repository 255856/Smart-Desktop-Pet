"""邮件地址校验与 MIME 内容提取。"""
from __future__ import annotations

import re
import base64
from email import policy
from email.errors import HeaderParseError
from email.headerregistry import Address
from email.parser import BytesParser
from html import escape
from html.parser import HTMLParser
from urllib.parse import unquote, urlsplit
import ipaddress

MAX_MESSAGE_BYTES = 8 * 1024 * 1024


def image_key(value):
    return unquote(str(value or "")).strip().casefold().removeprefix("cid:").strip("<> ")


def remote_image(value):
    """只保留可选择加载的公共 HTTP 图片地址，不由后端代理取图。"""
    try:
        url = urlsplit(value)
        host = url.hostname or ""
        if url.scheme not in {"http", "https"} or url.username or url.password:
            return False
        if not host or "." not in host or host.endswith((".local", ".localhost", ".internal")):
            return False
        try:
            return ipaddress.ip_address(host).is_global
        except ValueError:
            return True
    except ValueError:
        return False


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


def reply_target(original):
    """只接受一个明确的回复地址，禁止把多地址静默截成第一个。"""
    from email.utils import getaddresses
    values = getaddresses([original.get("reply_to") or original.get("sender") or ""])
    if len(values) != 1:
        raise ValueError("没有唯一回复地址，请在控制台查看原邮件")
    recipient = address(values[0][1])
    subject = original["subject"].strip()
    return recipient, (subject if subject.lower().startswith("re:") else "Re: " + subject)[:300].strip()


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
        elif tag in {"p", "div", "li", "tr", "h1", "h2", "h3"} and not self.skip:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def text_content(part):
    payload = part.get_payload(decode=True) or b""
    charset = part.get_content_charset() or "utf-8"
    if charset.lower() in {"gb2312", "gbk"}:
        charset = "gb18030"
    try:
        return payload.decode(charset, errors="replace")
    except LookupError:
        return payload.decode("utf-8", errors="replace")


def parse_message(raw: bytes) -> dict:
    if len(raw) > MAX_MESSAGE_BYTES:
        raise ValueError("邮件超过 8 MB，暂不下载，请在邮箱网页查看")
    message = BytesParser(policy=policy.default).parsebytes(raw)
    attachments, plain, html, inline_images = [], [], [], {}
    for index, part in enumerate(message.walk()):
        if part.is_multipart():
            continue
        filename = part.get_filename()
        keys = [image_key(part.get(name)) for name in ("content-id", "content-location") if part.get(name)]
        if keys and part.get_content_type() in {"image/png", "image/jpeg", "image/gif", "image/webp"}:
            content = part.get_payload(decode=True) or b""
            if len(content) <= 2 * 1024 * 1024:
                for key in keys:
                    inline_images[key] = "data:" + part.get_content_type() + ";base64," + base64.b64encode(content).decode("ascii")
        if filename or part.get_content_disposition() == "attachment":
            content = part.get_payload(decode=True) or b""
            attachments.append({"index": index, "name": header(filename or "附件", 180),
                                "size": len(content)})
    # get_body 遵循 multipart/alternative 和 related，避免把转发附件的正文拼进来。
    for kind, values in (("plain", plain), ("html", html)):
        part = message.get_body(preferencelist=(kind,))
        if part is not None:
            values.append(text_content(part))
    if plain:
        body = "\n".join(plain)
    else:
        parser = MailText()
        parser.feed("\n".join(html))
        body = "".join(parser.parts)
    return {"subject": header(message.get("subject")) or "（无主题）",
            "sender": header(message.get("from")), "to": header(message.get("to"), 2000),
            "date": header(message.get("date")), "message_id": header(message.get("message-id"), 500),
            "reply_to": header(message.get("reply-to"), 500),
            "references": header(message.get("references"), 3000),
            "body": body[:300000], "body_html": safe_mail_html("\n".join(html)[:300000], inline_images),
            "attachments": attachments}


class SafeMailHTML(HTMLParser):
    """保留排版与内嵌图片；外部图片只保留惰性地址，用户选择后才加载。"""
    tags = set("p div span br hr b strong i em u s small sub sup h1 h2 h3 h4 h5 h6 ul ol li blockquote pre code table thead tbody tfoot tr td th a img".split())
    void = {"br", "hr", "img"}
    blocked = {"script", "style", "head", "iframe", "object", "embed", "svg", "math", "template"}
    styles = set("color background-color font-size font-family font-weight font-style text-align text-decoration line-height border border-collapse border-spacing border-color border-width border-style border-radius padding padding-left padding-right padding-top padding-bottom margin margin-left margin-right margin-top margin-bottom width max-width height vertical-align white-space".split())

    def __init__(self, inline_images=None):
        super().__init__(convert_charrefs=True)
        self.output = []
        self.skip = []
        self.inline_images = {image_key(k): v for k, v in (inline_images or {}).items()}

    def handle_starttag(self, tag, attrs):
        if self.skip:
            if tag in self.blocked:
                self.skip.append(tag)
            return
        if tag in self.blocked:
            self.skip.append(tag)
            return
        if tag not in self.tags:
            return
        clean = []
        for key, value in attrs:
            value = value or ""
            if key in {"title", "alt", "align", "colspan", "rowspan", "width", "height"}:
                clean.append((key, value[:300]))
            elif key == "style":
                rules = []
                for rule in value.split(";"):
                    name, sep, val = rule.partition(":")
                    if sep and name.strip().lower() in self.styles and re.fullmatch(r"[\w\s#.,%()'\"+/-]+", val) and not re.search(r"url|expression|import", val, re.I):
                        rules.append(name.strip()+":"+val)
                clean.append((key, ";".join(rules)))
        if tag == "img":
            source = (dict(attrs).get("src") or "").strip()
            embedded = self.inline_images.get(image_key(source))
            if not embedded and re.fullmatch(r"data:image/(?:png|jpeg|gif|webp);base64,[A-Za-z0-9+/=\s]+", source, re.I) and len(source) <= 2_800_000:
                embedded = source
            if embedded:
                clean.append(("src", embedded))
                self.output.append("<img"+"".join(' '+k+'="'+escape(v, quote=True)+'"' for k, v in clean)+">")
                return
            if remote_image(source):
                clean += [("data-remote-src", source), ("referrerpolicy", "no-referrer")]
                self.output.append("<img"+"".join(' '+k+'="'+escape(v, quote=True)+'"' for k, v in clean)+">")
                return
            # 远程图片/追踪像素不自动联网，替代文本保留在正文。
            alt = dict(attrs).get("alt") or "图片（未加载外部资源）"
            self.output.append("<span>" + escape(alt) + "</span>")
            return
        self.output.append("<"+tag+"".join(' '+k+'="'+escape(v, quote=True)+'"' for k, v in clean)+">")

    def handle_endtag(self, tag):
        if self.skip:
            if tag == self.skip[-1]:
                self.skip.pop()
            return
        if tag in self.tags and tag not in self.void:
            self.output.append("</"+tag+">")

    def handle_data(self, data):
        if not self.skip:
            self.output.append(escape(data))


def safe_mail_html(value: str, inline_images=None) -> str:
    if not value.strip():
        return ""
    parser = SafeMailHTML(inline_images)
    parser.feed(value)
    parser.close()
    return "".join(parser.output)


def attachment(raw: bytes, index: int):
    message = BytesParser(policy=policy.default).parsebytes(raw)
    for i, part in enumerate(message.walk()):
        if i == index and (part.get_filename() or part.get_content_disposition() == "attachment"):
            name = header(part.get_filename() or "附件", 180).replace("\\", "/").split("/")[-1]
            return name or "附件", part.get_payload(decode=True) or b""
    raise ValueError("附件不存在")
