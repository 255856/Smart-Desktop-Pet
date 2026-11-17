"""公开音源解析、搜索回退和任务边界。"""
import http.server
import threading
import time

import pytest

from app.infra.mcp import voice_server as vs
from scripts.rvc.audio_source import MAX_REQUESTS, audio_urls, probe_audio
from scripts.rvc.rvc_fetch import download


@pytest.fixture
def source_site(monkeypatch):
    from app.core.network import public_http
    resolve = public_http.resolve_public_address

    def local_test_resolve(url):
        if url.host == '127.0.0.1' and url.port == server.server_port:
            return '127.0.0.1'
        return resolve(url)

    monkeypatch.setattr('scripts.rvc.audio_source.public_stream',
                        lambda *a, **kw: public_http.public_stream(*a, **kw, resolve=local_test_resolve))
    routes, requests = {}, []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append((self.path, self.headers.get('Referer')))
            code, headers, body = routes.get(self.path, (404, {}, b'missing'))
            if callable(body):
                code, headers, body = body(self)
            self.send_response(code)
            for k, v in headers.items():
                self.send_header(k, v)
            if 'Content-Length' not in headers:
                self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield 'http://127.0.0.1:%d' % server.server_port, routes, requests
    finally:
        server.shutdown()
        server.server_close()
        thread.join(2)


def test_fake_mp3_rejected_even_with_audio_content_type(source_site, tmp_path):
    base, routes, _ = source_site
    routes['/fake.mp3'] = (200, {'Content-Type': 'audio/mpeg'}, b'<html>login</html>')
    assert vs._probe_audio(base + '/fake.mp3') is None
    with pytest.raises(RuntimeError, match='不是音频'):
        download(base + '/fake.mp3', tmp_path / 'out')
    assert not list(tmp_path.iterdir())


def test_audio_endpoint_does_not_need_extension_or_mime(source_site, tmp_path):
    base, routes, _ = source_site
    body = b'ID3' + bytes(range(256)) * 20
    routes['/stream?id=1'] = (200, {'Content-Type': 'application/octet-stream'}, body)
    assert probe_audio(base + '/stream?id=1')['url'] == base + '/stream?id=1'
    assert download(base + '/stream?id=1', tmp_path / 'out') == len(body)
    assert (tmp_path / 'out').read_bytes() == body


@pytest.mark.parametrize('markup', [
    '<audio src="stream?id=1&amp;key=a"></audio>',
    '<audio><source src="stream?id=1&amp;key=a"></audio>',
    '<meta property="og:audio" content="stream?id=1&amp;key=a">',
    '<script type="application/ld+json">{"@type":"AudioObject",'
    '"contentUrl":"stream?id=1&key=a"}</script>',
    '<script>{"player":{"audioUrl":"stream?id=1&key=a"}}</script>',
    '{"audio":"stream?id=1&key=a"}',
])
def test_player_media_metadata(markup):
    assert audio_urls(markup, 'https://example.org/music/one') == [
        'https://example.org/music/stream?id=1&key=a']


def test_escaped_player_links_and_relative_filename():
    assert audio_urls(r'<script>var player={"url":"https:\/\/cdn.example/a.mp3?x=1\u0026y=2"}</script>',
                      'https://example.org/') == ['https://cdn.example/a.mp3?x=1&y=2']
    assert audio_urls('<a href="song.mp3">download</a>', 'https://example.org/dir/page') == [
        'https://example.org/dir/song.mp3']
    assert audio_urls('<audio src="file:///C:/private.wav"></audio>', 'https://example.org/') == []


def test_redirect_base_referer_and_next_embedded_candidate(source_site, tmp_path):
    base, routes, requests = source_site
    routes['/old'] = (302, {'Location': '/music/page'}, b'')
    routes['/music/page'] = (200, {'Content-Type': 'text/html'},
                             b'<audio><source src="bad"><source src="stream"></audio>')
    routes['/music/bad'] = (403, {}, b'denied')
    body = b'ID3' + b'\0' * 100

    def require_referer(request):
        assert request.headers.get('Referer') == base + '/music/page'
        return 200, {}, body

    routes['/music/stream'] = (200, {}, require_referer)
    assert download(base + '/old', tmp_path / 'out') == len(body)
    assert (tmp_path / 'out').read_bytes() == body
    assert [p for p, _ in requests] == ['/old', '/music/page', '/music/bad', '/music/stream']


def test_page_cycles_are_bounded(source_site, tmp_path):
    base, routes, requests = source_site
    routes['/one'] = (200, {}, b'<audio src="/two"></audio>')
    routes['/two'] = (200, {}, b'<audio src="/one"></audio>')
    with pytest.raises(RuntimeError, match='不是音频'):
        download(base + '/one', tmp_path / 'out', timeout=2)
    assert len(requests) == 2
    assert len(requests) <= MAX_REQUESTS
    assert not list(tmp_path.iterdir())


def test_truncated_audio_not_published(source_site, tmp_path):
    base, routes, _ = source_site
    # Content-Length 大于实际发送内容。
    routes['/short'] = (200, {'Content-Length': '1000'}, b'ID3' + b'\0' * 50)
    with pytest.raises(RuntimeError, match='下载不完整'):
        download(base + '/short', tmp_path / 'out')
    assert not list(tmp_path.iterdir())


def test_search_deduplicates_failed_pages_across_queries(monkeypatch):
    calls = []
    monkeypatch.setattr(vs, '_project_web_search', lambda *a, **kw: ([
        {'title': '座位 承桓', 'url': 'https://example.org/song'},
        {'title': '座位 承桓', 'url': 'https://example.org/song'}], 'Tavily', []))
    monkeypatch.setattr(vs, '_probe_audio', lambda url: calls.append(url))
    assert vs._search_direct_links('座位', '承桓')[0] is None
    assert calls == ['https://example.org/song']


def test_search_accepts_matching_page_and_skips_wrong_artist(monkeypatch):
    calls = []
    monkeypatch.setattr(vs, '_project_web_search', lambda *a, **kw: ([
        {'title': '座位 另一歌手', 'url': 'https://example.org/wrong.mp3'},
        {'title': '座位 承桓', 'url': 'https://example.org/play/1'}], 'Tavily', []))

    def probe(url):
        calls.append(url)
        return {'type': 'audio/mpeg'}

    monkeypatch.setattr(vs, '_probe_audio', probe)
    assert vs._search_direct_links('座位', '承桓')[0] == 'https://example.org/play/1'
    assert calls == ['https://example.org/play/1']


def test_netease_tries_next_matching_free_record(monkeypatch):
    monkeypatch.setattr(vs, '_search_direct_links', lambda *a: (None, '', []))
    monkeypatch.setattr(vs, '_netease_candidates', lambda *a: [
        {'id': 1, 'name': '座位', 'artists': [{'name': '另一歌手'}]},
        {'id': 2, 'name': '座位', 'artists': [{'name': '承桓'}], 'fee': 1},
        {'id': 5, 'name': '座位（架子鼓版）', 'artists': [{'name': '承桓'}]},
        {'id': 3, 'name': '座位', 'artists': [{'name': '承桓'}]},
        {'id': 4, 'name': '座位', 'artists': [{'name': '承桓'}]},
    ])
    calls = []

    def direct(sid):
        calls.append(sid)
        return 'https://cdn.example/song.mp3' if sid == 4 else None

    monkeypatch.setattr(vs, '_netease_direct_url', direct)
    assert vs._find_audio_url('座位', '承桓')[0] == 'https://cdn.example/song.mp3'
    assert calls == [3, 4]


def test_song_title_quotes_preserve_song_name():
    assert vs._norm_text('《座位》') == '座位'
    assert vs._norm_text('座位（架子鼓版）') != vs._norm_text('座位')


def test_song_search_does_not_filter_out_older_pages(monkeypatch):
    from app.agents.tools import _search
    calls = []

    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {'results': [{'title': '座位 承桓', 'url': 'https://example.org/song'}]}

    class Client:
        def post(self, url, *, json, timeout=None):
            calls.append(json)
            return Response()

    monkeypatch.setattr(_search._http, 'get_client', lambda timeout: Client())
    monkeypatch.setattr(vs, '_tavily_key', lambda: 'test-key')
    assert vs._project_web_search('座位 承桓')[1] == 'Tavily'
    assert 'days' not in calls[-1]
    _search._tavily_search('今日新闻', 1, 'test-key', 1)
    assert calls[-1]['days'] == 30


def test_search_deadline_stops_new_requests(monkeypatch):
    with vs._audio_search_scope() as state:
        state['deadline'] = time.monotonic() - 1
        monkeypatch.setattr(vs, '_project_web_search', lambda *a: pytest.fail('deadline exceeded'))
        assert vs._find_audio_url('座位')[0] is None


def test_cancellation_and_service_switch_stop_search(monkeypatch):
    from app.modules.voice import service
    monkeypatch.setattr(service, 'voice_service_enabled', lambda: False)
    monkeypatch.setattr(vs, '_project_web_search', lambda *a: pytest.fail('service disabled'))
    with pytest.raises(vs.JobCancelled, match='关闭'):
        vs._find_audio_url('座位')


def test_provided_url_failure_retries_once(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(vs, '_warm_rvc_check', lambda cfg: None)
    monkeypatch.setattr(vs, '_voice_lib_dir', lambda cfg: tmp_path)
    monkeypatch.setattr(vs, '_separate_model', lambda cfg: (None, None))
    monkeypatch.setattr(vs, '_wav_info', lambda path: (100, 3))
    monkeypatch.setattr(vs, '_out_dir', lambda cfg: tmp_path)
    monkeypatch.setattr(vs, '_run_convert', lambda *a: (False, 'conversion reached'))
    (tmp_path / 'song.wav').write_bytes(b'RIFF\0\0\0\0WAVE')

    def fetch(cfg, url, *args):
        calls.append(url)
        if len(calls) == 1:
            return {'ok': False, 'stage': '下载', 'error': '403'}
        return {'ok': True, 'payload': {'name': 'song.wav'}}

    def find(song, artist, *, exclude):
        assert exclude == ('https://example.org/expired.mp3',)
        return 'https://example.org/new', 'backup', ''

    monkeypatch.setattr(vs, '_run_fetch', fetch)
    monkeypatch.setattr(vs, '_find_audio_url', find)
    ok, info = vs._cover_worker({}, {}, '座位', '承桓', 'https://example.org/expired.mp3', 'cover_test')
    assert not ok and 'conversion reached' in info['error']
    assert calls == ['https://example.org/expired.mp3', 'https://example.org/new']
