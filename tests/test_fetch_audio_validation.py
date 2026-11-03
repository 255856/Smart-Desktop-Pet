# -*- coding: utf-8 -*-
"""下载到的到底是不是音频：搜索给的常常是播放页/下载页。

现场事故（2026-11-03 13:48）：点歌后下载回来 4.7KB 的 <!DOCTYPE html>，
一路走到 ffmpeg 还因为 .raw 后缀被当成 rawvideo，报「Invalid pixel format」
—— 真正的原因（拿到的是网页）完全看不出来。

现在两条规矩：
  R1 网页里能捞出音频直链 → 自动改下直链（相对/协议相对/绝对都认）
  R2 捞不到 → 当场报「下载到的不是音频」，不许进 ffmpeg
"""
from __future__ import annotations

import glob
import http.server
import os
import socketserver
import sys
import tempfile
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scripts.rvc.rvc_fetch import _audio_url_in_html, _sniff_kind, download  # noqa: E402

WAVS = sorted(glob.glob(str(ROOT / "data" / "voice_out" / "*.wav")))
pytestmark = pytest.mark.skipif(not WAVS, reason="机器上没有现成的 wav 当音源")


def _serve(handler_cls):
    srv = socketserver.TCPServer(("127.0.0.1", 0), handler_cls)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, "http://127.0.0.1:%d" % srv.server_address[1]


@pytest.fixture(scope="module")
def wav_bytes():
    return open(WAVS[0], "rb").read()


def test_r1_page_with_link_follows_to_audio(wav_bytes, tmp_path):
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path.startswith("/song"):
                body = wav_bytes
                ctype = "audio/wav"
            else:
                body = b'<!DOCTYPE html><html><a href="/song.wav">dl</a></html>'
                ctype = "text/html"
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv, base = _serve(H)
    try:
        dest = tmp_path / "out.bin"
        n = download(base + "/page.html", str(dest), stall_seconds=5, timeout=20)
        assert n == len(wav_bytes)
        assert _sniff_kind(str(dest)) == "audio"
    finally:
        srv.shutdown()


def test_r2_page_without_link_is_rejected(wav_bytes, tmp_path):
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = b"<!DOCTYPE html><html><body>nothing here</body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv, base = _serve(H)
    try:
        with pytest.raises(RuntimeError) as ei:
            download(base + "/x", str(tmp_path / "out.bin"), stall_seconds=5, timeout=20)
        msg = str(ei.value)
        assert "不是音频" in msg
        assert "播放页" in msg or "直链" in msg
        assert not (tmp_path / "out.bin").exists()
        assert not list(tmp_path.glob("*.part")), "失败不许留半成品"
    finally:
        srv.shutdown()


def test_sniff_recognizes_common_audio_and_html(tmp_path):
    cases = {
        "a.mp3": b"ID3\x03\x00" + b"\x00" * 32,
        "b.mp3": b"\xff\xfb\x90\x00" + b"\x00" * 32,
        "c.wav": b"RIFF\x24\x00\x00\x00WAVE",
        "d.flac": b"fLaC\x00\x00\x00\x22",
        "e.html": b"<!DOCTYPE html><html>",
    }
    for name, head in cases.items():
        p = tmp_path / name
        p.write_bytes(head)
        want = "html" if name.endswith(".html") else "audio"
        assert _sniff_kind(str(p)) == want, name


def test_relative_link_is_resolved_against_page(tmp_path):
    p = tmp_path / "page.html"
    p.write_text('<a href="/media/x.mp3">dl</a>', encoding="utf-8")
    assert _audio_url_in_html(str(p), "https://site.example/song/1") == "https://site.example/media/x.mp3"
