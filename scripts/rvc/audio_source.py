"""公开音频的内容识别与播放页解析，供探测器和下载器共用。"""
from __future__ import annotations

import html
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from html.parser import HTMLParser

USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36"
PAGE_BYTES = 512 * 1024
MAX_REQUESTS = 8
_EXT = re.compile(r"\.(?:mp3|m4a|flac|wav|aac|ogg|opus|wma)(?:[?#]|$)", re.I)


def sniff_kind(head: bytes) -> str:
    if head.startswith((b'ID3', b'\xff\xfb', b'\xff\xf3', b'\xff\xf2',
                        b'fLaC', b'OggS', b'\xff\xf1', b'\xff\xf9', b'\x30\x26\xb2\x75')):
        return 'audio'
    if head.startswith(b'RIFF') and head[8:12] == b'WAVE':
        return 'audio'
    if len(head) >= 12 and head[4:8] == b'ftyp':
        return 'audio'
    low = head[:512].lstrip(b'\xef\xbb\xbf \t\r\n').lower()
    if low.startswith(b'<'):
        return 'html'
    if low[:1] in (b'{', b'['):
        return 'json'
    return 'unknown'


def http_url(value: str, base: str = '') -> str:
    value = html.unescape(str(value or '')).strip().replace('\\/', '/')
    if not value:
        return ''
    url = urllib.parse.urljoin(base, value)
    try:
        p = urllib.parse.urlsplit(url)
        if p.scheme not in ('http', 'https') or not p.hostname or p.username or p.password:
            return ''
    except ValueError:
        return ''
    return urllib.parse.urldefrag(url)[0]


class _MediaParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.urls = []
        self.audio_depth = 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == 'audio':
            self.audio_depth += 1
        if tag == 'audio' or (tag == 'source' and (
                self.audio_depth or (a.get('type') or '').startswith('audio/'))):
            self.urls.append(a.get('src') or '')
        if tag == 'meta' and (a.get('property') or a.get('name') or '').lower() in (
                'og:audio', 'og:audio:url', 'og:audio:secure_url', 'twitter:player:stream'):
            self.urls.append(a.get('content') or '')

    def handle_endtag(self, tag):
        if tag == 'audio':
            self.audio_depth = max(0, self.audio_depth - 1)


def audio_urls(text: str, base: str) -> list[str]:
    """读取媒体标签、播放器数据和带音频扩展名的链接，不执行脚本。"""
    text = text[:PAGE_BYTES]
    parser = _MediaParser()
    parser.feed(text)
    candidates = list(parser.urls)
    blocks = re.findall(r'<script\b[^>]*>(.*?)</script\s*>', text, re.I | re.S)
    if text.lstrip().startswith(('{', '[')):
        blocks.append(text)
    for block in blocks:
        try:
            data = json.loads(block)
        except (ValueError, RecursionError):
            continue

        def walk(obj, depth=0):
            if depth > 12:
                return
            if isinstance(obj, dict):
                is_audio = obj.get('@type') in ('AudioObject', 'MusicRecording')
                for k, v in obj.items():
                    if isinstance(v, str) and (k in ('audio', 'audioUrl', 'musicUrl', 'mp3')
                                               or (is_audio and k == 'contentUrl')):
                        candidates.append(v)
                    elif isinstance(v, (list, dict)):
                        walk(v, depth + 1)
            elif isinstance(obj, list):
                for v in obj:
                    walk(v, depth + 1)
        walk(data)
    decoded = html.unescape(text).replace('\\/', '/')
    decoded = re.sub(r'\\u002[fF]', '/', decoded)
    decoded = re.sub(r'\\u0026', '&', decoded)
    explicit = len(candidates)
    candidates.extend(re.findall(
        r'''["'=\s(]([^\s"'<>\\]+\.(?:mp3|m4a|flac|wav|aac|ogg|opus|wma)(?:\?[^\s"'<>\\]*)?)''',
        decoded, re.I))
    result = []
    for i, value in enumerate(candidates):
        url = http_url(value, base)
        # 标签和结构化播放器数据允许没有扩展名的媒体接口。
        if url and (i < explicit or _EXT.search(url)):
            if url not in result:
                result.append(url)
    return result[:MAX_REQUESTS]


@dataclass
class AudioResponse:
    response: object
    head: bytes
    url: str
    referer: str


class _Redirects(urllib.request.HTTPRedirectHandler):
    max_redirections = 4
    max_repeats = 2

    def __init__(self, deadline, timeout, check):
        self.deadline, self.timeout, self.check = deadline, timeout, check

    def http_error_302(self, req, fp, code, msg, headers):
        self.check()
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            fp.close()
            raise RuntimeError('音源解析超时')
        req.timeout = min(self.timeout, remaining)
        return super().http_error_302(req, fp, code, msg, headers)

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302


def open_audio(url: str, *, deadline: float, timeout: float = 8.0,
               check=lambda: None) -> AudioResponse:
    """返回已核验文件头的流；调用者负责关闭 response。"""
    queue = [(http_url(url), '', 0)]
    seen = set()
    errors = []
    opener = urllib.request.build_opener(_Redirects(deadline, timeout, check))
    while queue and len(seen) < MAX_REQUESTS:
        check()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise RuntimeError('音源解析超时')
        current, referer, depth = queue.pop(0)
        if not current or current in seen:
            continue
        seen.add(current)
        headers = {'User-Agent': USER_AGENT, 'Accept-Encoding': 'identity'}
        if referer:
            headers['Referer'] = referer
        response = None
        try:
            response = opener.open(
                urllib.request.Request(current, headers=headers),
                timeout=max(0.05, min(timeout, remaining)))
            final_url = response.geturl()
            seen.add(final_url)
            read = getattr(response, 'read1', None) or response.read
            head = b''
            while len(head) < 16:
                check()
                if time.monotonic() >= deadline:
                    raise RuntimeError('音源解析超时')
                chunk = read(4096)
                if not chunk:
                    break
                head += chunk
            kind = sniff_kind(head)
            if kind == 'audio':
                return AudioResponse(response, head, final_url, referer)
            ctype = (response.headers.get('Content-Type') or '').lower()
            if kind in ('html', 'json') or 'text/html' in ctype:
                while len(head) < PAGE_BYTES:
                    check()
                    if time.monotonic() >= deadline:
                        raise RuntimeError('音源解析超时')
                    chunk = read(min(16384, PAGE_BYTES - len(head)))
                    if not chunk:
                        break
                    head += chunk
                charset = response.headers.get_content_charset() or 'utf-8'
                try:
                    text = head.decode(charset, 'replace')
                except LookupError:
                    text = head.decode('utf-8', 'replace')
                if depth < 2:
                    queue[0:0] = [(u, final_url, depth + 1) for u in audio_urls(text, final_url)
                                  if u not in seen]
            errors.append('下载到的不是音频：播放页或接口未提供可用音频')
        except (OSError, ValueError) as exc:
            errors.append('音源请求失败：%s' % exc)
            if isinstance(exc, urllib.error.HTTPError):
                exc.close()
        except BaseException:
            if response is not None:
                response.close()
            raise
        if response is not None:
            response.close()
    raise RuntimeError(errors[-1] if errors else '没有可用的 HTTP 音源')


def probe_audio(url: str, timeout: float = 8.0, check=lambda: None) -> dict:
    stream = open_audio(url, deadline=time.monotonic() + timeout, timeout=timeout,
                        check=check)
    with stream.response as response:
        return {'type': response.headers.get_content_type(),
                'size': response.headers.get('Content-Length'),
                'url': stream.url, 'referer': stream.referer}
