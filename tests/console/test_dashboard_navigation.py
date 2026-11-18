from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.modules.console.navigation import register_navigation_routes


@pytest.fixture
def client():
    app = FastAPI()
    register_navigation_routes(app)
    with TestClient(app) as client:
        yield client


def test_navigation_reuses_acknowledged_page_and_recovers_after_close(client):
    assert client.post('/api/desktop/navigate', json={'page': 'inbox'}).json() == {'reused': False}
    with client.websocket_connect('/api/desktop/navigation', headers={'origin': 'http://testserver'}) as socket:
        assert socket.receive_json()['type'] == 'ready'
        with ThreadPoolExecutor() as pool:
            response = pool.submit(client.post, '/api/desktop/navigate', json={'page': 'memory'})
            message = socket.receive_json()
            assert message['type'] == 'navigate' and message['page'] == 'memory'
            socket.send_json({'type': 'ack', 'id': message['id']})
            assert response.result().json() == {'reused': True}
    assert client.post('/api/desktop/navigate', json={'page': 'inbox'}).json() == {'reused': False}


@pytest.mark.parametrize('origin,host', [
    ('https://example.com', 'testserver'), ('null', 'testserver'),
    ('', 'testserver'), ('http://example.com', 'example.com'),
    ('http://testserver/path', 'testserver'),
])
def test_navigation_rejects_untrusted_origin(client, origin, host):
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect('/api/desktop/navigation', headers={'origin': origin, 'host': host}):
            pass


@pytest.mark.parametrize('page', ['missing', ['today'], {'page': 'today'}, [], {}, 3])
def test_navigation_rejects_invalid_pages(client, page):
    assert client.post('/api/desktop/navigate', json={'page': page}).status_code == 400


def test_navigation_skips_unresponsive_page(client):
    with client.websocket_connect('/api/desktop/navigation', headers={'origin': 'http://testserver'}) as socket:
        socket.receive_json()
        response = client.post('/api/desktop/navigate', json={'page': 'inbox'})
        assert response.json() == {'reused': False}


def test_navigation_prefers_latest_active_page(client):
    headers = {'origin': 'http://testserver'}
    with client.websocket_connect('/api/desktop/navigation', headers=headers) as first:
        first.receive_json()
        with client.websocket_connect('/api/desktop/navigation', headers=headers) as second:
            second.receive_json()
            with ThreadPoolExecutor() as pool:
                response = pool.submit(client.post, '/api/desktop/navigate', json={'page': 'inbox'})
                message = second.receive_json()
                second.send_json({'type': 'ack', 'id': message['id']})
                assert response.result().json() == {'reused': True}
                first.send_json({'type': 'active'})
                response = pool.submit(client.post, '/api/desktop/navigate', json={'page': 'memory'})
                message = first.receive_json()
                assert message['page'] == 'memory'
                first.send_json({'type': 'ack', 'id': message['id']})
                assert response.result().json() == {'reused': True}


def test_browser_launcher_opens_page_only_when_reuse_fails():
    from app.main import open_dashboard_in_browser
    with patch('app.core.qt.dashboard_browser.reuse_dashboard', return_value=True), patch('app.main.open_in_browser') as opened:
        open_dashboard_in_browser(8766, 'inbox')
        opened.assert_not_called()
    with patch('app.core.qt.dashboard_browser.reuse_dashboard', return_value=False), patch('app.main.open_in_browser') as opened:
        open_dashboard_in_browser(8766, 'memory')
        opened.assert_called_once_with('http://127.0.0.1:8766#memory')


def test_browser_reuse_returns_false_when_service_is_unavailable():
    from app.core.qt.dashboard_browser import reuse_dashboard
    with patch('urllib.request.urlopen', side_effect=OSError('offline')):
        assert not reuse_dashboard('http://127.0.0.1:8766', 'today')
