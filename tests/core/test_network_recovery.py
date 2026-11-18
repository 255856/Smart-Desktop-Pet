"""A real local socket disconnect must not poison the next streamed request."""
import asyncio
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx

from app.agents.llm.response import (ChatMessage)
from app.agents.llm.llm_client import (LLMClient)
from app.core.configuration.config import (LLMConfig)
from app.ui.chat_window.worker import USER_FRIENDLY_NETWORK_ERROR, _failure_message


def test_disconnect_then_success_with_same_client():
    class Handler(BaseHTTPRequestHandler):
        requests = 0

        def log_message(self, *args):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers.get('Content-Length', 0)))
            type(self).requests += 1
            if self.requests == 1:
                self.connection.shutdown(socket.SHUT_RDWR)
                self.connection.close()
                return
            data = json.dumps({'choices': [{'delta': {'content': '连接恢复了。'}}]}, ensure_ascii=False)
            body = f'data: {data}\n\ndata: [DONE]\n\n'.encode('utf8')
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    async def exercise():
        cfg = LLMConfig(base_url=f'http://127.0.0.1:{server.server_port}/v1', api_key='synthetic')
        async with LLMClient(cfg, '测试', request_timeout_s=2) as client:
            await client._client.aclose()
            client._client = httpx.AsyncClient(trust_env=False, timeout=2)
            messages = [ChatMessage(role='user', content='连接测试')]
            try:
                await client.chat_once(messages)
            except httpx.RemoteProtocolError as exc:
                failure = _failure_message(exc)
            else:
                raise AssertionError('The first connection should be disconnected')
            recovered = await client.chat_once(messages)
            return failure, recovered

    try:
        failure, recovered = asyncio.run(exercise())
        assert failure == USER_FRIENDLY_NETWORK_ERROR
        assert recovered == '连接恢复了。'
        assert Handler.requests == 2
    finally:
        server.shutdown()
        server.server_close()
        thread.join(2)
