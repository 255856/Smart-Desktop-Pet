"""在临时数据和独立 Chromium 中验证控制台布局与交互。"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import socket
import sys
import tempfile
import threading
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))


def verify(output: Path):
    import uvicorn
    from playwright.sync_api import sync_playwright
    from app.brain.trace import TraceRecorder
    from app.core.notifications import NotificationStore
    from app.core.pet_settings import SettingsService
    from app.core.settings_store import SettingsStore
    from app.web import dashboard
    from fake_sidecar import FakeSidecar

    output.mkdir(parents=True, exist_ok=True)
    checks, errors = [], []
    with tempfile.TemporaryDirectory(prefix='pet-browser-ui-') as temp:
        root = Path(temp)
        (root / 'assets/avatars').mkdir(parents=True)
        shutil.copyfile(ROOT / 'app/web/static/companion-art.jpg', root / 'assets/avatars/test.jpg')
        (root / 'config.yaml').write_text('llm:\n  model: local-test\n  base_url: http://127.0.0.1:1/v1\ncharacter:\n  name: 小汐\nspeech:\n  enabled: false\n', 'utf-8')
        settings = SettingsService(SettingsStore(root / 'settings.json'), project_root=root)
        values = settings.values()
        values.update(renderer='live2d', scale=.6, always_on_top=True, mouse_tracking=True, ui_theme='light')
        calls = []
        checked = [False]
        reminder_at = time.time() + 720

        class Control:
            base_url = 'http://127.0.0.1:1'

            def health(self):
                return {'ok': True}

            def schema(self):
                return {'schema': settings.schema()}

            def settings(self):
                return {'values': values.copy()}

            def appearance(self):
                return {'appearance': {'available': True, 'groups': [
                    {'id': 'emotion', 'label': '表情', 'kind': 'emotion', 'items': [('natural', '日常'), ('happy', '开心')]},
                    {'id': 'accessory', 'label': '配件', 'items': [('hat', '帽子')]},
                ], 'active': [], 'models': []}}

            def avatars(self):
                return {'avatars': [{'path': 'assets/avatars/test.jpg', 'name': '测试头像', 'group': '测试'}]}

            def update_settings(self, changes):
                values.update(changes)
                return {'ok': True, 'applied': list(changes)}

            def action(self, action, **params):
                calls.append(action)
                if action == 'companion_snapshot':
                    return {'ok': True, 'name': '小汐', 'avatar': 'assets/avatars/test.jpg', 'checked_in': checked[0],
                            'pet': {'level': 12, 'feeling': 86, 'strength': 72, 'strength_food': 64, 'money': 100},
                            'reminders': [{'id': 'test', 'text': '起身喝点水', 'fire_at': reminder_at}]}
                if action == 'checkin':
                    checked[0] = True
                if action == 'voice_profiles':
                    return {'items': []}
                return {'ok': True, 'message': '本地测试操作完成'}

        now = int(time.time() * 1000)
        sidecar = FakeSidecar([{'id': str(i), 'text': text, 'kind': 'fact', 'category': 'preference',
                                'status': 'active', 'importance': .8, 'createdAt': now, 'updatedAt': now}
                               for i, text in enumerate(['喜欢春天', '一起散步', '喜欢热茶', '周末看书'])])
        recorder = TraceRecorder(root / 'traces.db')
        for text in ['下雨天适合听什么歌？', '帮我整理一下今天要做的事']:
            rid = recorder.begin_run(text)
            recorder.end_run(rid, final_answer='测试记录', status='success')
        recorder.close()
        store = NotificationStore(root / 'notifications.db')
        notice = store.publish('休息一下', '起身喝水。', category='reminder')
        with patch.object(dashboard, '_project_root', lambda: root), \
             patch.object(dashboard, '_pet_control', lambda *a, **k: Control()), \
             patch.object(dashboard, '_voice_payload', lambda **k: {'tts': {'up': True}, 'rvc': {'weight_ok': True, 'python_ok': True}}), \
             patch('app.brain.memory_client._urllib_http', sidecar.handle), \
             patch.dict(os.environ, {'DESKTOP_PET_TOKEN_LEDGER': str(root / 'usage.jsonl')}):
            app = dashboard.create_app(root / 'traces.db')
            listener = socket.socket()
            listener.bind(('127.0.0.1', 0))
            port = listener.getsockname()[1]
            server = uvicorn.Server(uvicorn.Config(app, log_level='error', lifespan='on'))
            worker = threading.Thread(target=server.run, kwargs={'sockets': [listener]}, daemon=True)
            worker.start()
            deadline = time.monotonic() + 15
            while not server.started and time.monotonic() < deadline:
                time.sleep(.05)
            assert server.started, '控制台未启动'
            try:
                with sync_playwright() as pw:
                    browser = pw.chromium.launch(headless=True, executable_path=pw.chromium.executable_path,
                                                 args=['--enable-unsafe-swiftshader'])
                    context = browser.new_context(viewport={'width': 1440, 'height': 1000}, device_scale_factor=1)
                    page = context.new_page()
                    page.on('pageerror', lambda error: errors.append(str(error)))
                    page.goto(f'http://127.0.0.1:{port}', wait_until='networkidle')
                    page.wait_for_selector('body[data-desktop-connected="true"]')
                    page.get_by_role('heading', name='有好好休息吗？').wait_for()
                    page.screenshot(path=output / 'today-light.png', full_page=True)
                    assert page.locator('.today-quick button').count() == 4
                    assert '帮我整理' in page.locator('.today-conversation').first.inner_text()
                    assert page.locator('#sidebarCompanion img').evaluate('(el)=>el.complete&&el.naturalWidth>0')
                    for label in ['聊一会儿', '喂点好吃的', '每日签到']:
                        page.get_by_role('button', name=label, exact=True).click()
                    page.get_by_role('button', name='今日已签到', exact=True).wait_for(state='visible')
                    assert all(action in calls for action in ['open_chat', 'open_pet_panel', 'checkin'])
                    checks.append('真实 HTTP 首页、提醒、会话、快捷操作和签到状态')
                    page.locator('.tab[data-view="settings"]').click()
                    scale = page.locator('[data-set="scale"]')
                    scale.wait_for()
                    scale.fill('0.75')
                    scale.dispatch_event('input')
                    page.locator('[data-pet-pane="interaction"]').click()
                    page.locator('[data-pet-pane="appearance"]').click()
                    assert scale.input_value() == '0.75'
                    page.evaluate('scrollTo(0,0)')
                    page.wait_for_selector('#actionToast', state='hidden')
                    page.screenshot(path=output / 'pet-light.png', full_page=True)
                    page.get_by_role('button', name='保存修改', exact=True).click()
                    page.wait_for_function('document.getElementById("settingsDirtyCount").textContent.includes("没有未保存")')
                    assert values['scale'] == .75
                    checks.append('桌宠双栏、分类切换保留草稿、真实保存接口')
                    page.locator('.tab[data-view="memory"]').click()
                    page.wait_for_function('document.querySelectorAll("#memGrid details").length>0')
                    assert page.locator('#memNet').evaluate('(el)=>el.classList.contains("active")')
                    assert page.locator('#memNet canvas').evaluate('(el)=>!!el.getContext("webgl")')
                    page.screenshot(path=output / 'memory-light.png', full_page=True)
                    page.locator('#memMode [data-mode="list"]').click()
                    page.locator('#memorySearch').fill('春天')
                    assert page.locator('#memGrid details').count() == 1
                    checks.append('记忆网络图默认打开、真实 WebGL 上下文、列表搜索')
                    page.locator('.tab[data-view="inbox"]').click()
                    page.locator('[data-notification]').first.click()
                    page.get_by_role('button', name='标为已处理', exact=True).click()
                    page.wait_for_function('document.querySelector("[data-inbox-action=reopen]")')
                    assert store.get(notice['id'])['handled_at']
                    page.screenshot(path=output / 'inbox-light.png', full_page=True)
                    page.locator('[data-category="email"]').click()
                    page.get_by_text('连接邮箱', exact=True).wait_for()
                    page.screenshot(path=output / 'mail-disconnected.png', full_page=True)
                    checks.append('通知阅读和处理、真实数据库落盘、邮箱未连接页')
                    for width in [1440, 1024, 760, 390]:
                        page.set_viewport_size({'width': width, 'height': 1000})
                        for view in ['today', 'settings', 'inbox', 'memory', 'voice', 'cost', 'runs', 'tools', 'decision', 'state', 'config', 'health']:
                            page.evaluate('(name)=>navigatePage(name)', view)
                            page.wait_for_timeout(120)
                            overflow = page.evaluate('document.documentElement.scrollWidth>innerWidth+1')
                            assert not overflow, f'{width}px {view} 横向溢出'
                        page.evaluate('navigatePage("today")')
                        page.screenshot(path=output / f'today-{width}.png', full_page=True)
                    page.set_viewport_size({'width': 1440, 'height': 1000})
                    page.evaluate('setThemeMode("dark")')
                    page.wait_for_function('document.documentElement.dataset.theme==="dark"')
                    page.screenshot(path=output / 'today-dark.png', full_page=True)
                    checks.append('12 个页面 × 4 种宽度无横向溢出、浅深主题')
                    from app.core.dashboard_browser import reuse_dashboard
                    with patch('app.core.dashboard_browser.focus_dashboard'):
                        for view in ['settings', 'inbox', 'memory', 'today', 'inbox']:
                            result = []
                            request = threading.Thread(target=lambda: result.append(reuse_dashboard(f'http://127.0.0.1:{port}', view)))
                            request.start()
                            while request.is_alive():
                                page.wait_for_timeout(40)
                            assert result == [True]
                            assert page.evaluate('location.hash') == '#' + view
                            assert len(context.pages) == 1
                    page.close()
                    deadline = time.monotonic() + 2
                    while reuse_dashboard(f'http://127.0.0.1:{port}', 'inbox') and time.monotonic() < deadline:
                        time.sleep(.05)
                    assert not reuse_dashboard(f'http://127.0.0.1:{port}', 'inbox')
                    from app.main import open_dashboard_in_browser
                    opened = []
                    with patch('app.main.open_in_browser', opened.append), patch('app.core.dashboard_browser.focus_dashboard'):
                        open_dashboard_in_browser(port, 'inbox')
                        assert opened == [f'http://127.0.0.1:{port}#inbox']
                        reopened = context.new_page()
                        reopened.goto(opened[0], wait_until='networkidle')
                        reopened.wait_for_selector('body[data-desktop-connected="true"]')
                        assert reopened.locator('#view-inbox').is_visible()
                        result = []
                        request = threading.Thread(target=lambda: result.append(open_dashboard_in_browser(port, 'memory')))
                        request.start()
                        while request.is_alive():
                            reopened.wait_for_timeout(40)
                        assert reopened.evaluate('location.hash') == '#memory'
                        assert len(opened) == 1 and len(context.pages) == 1
                    checks.append('桌面入口连续切换复用同一标签、关闭后新建并恢复复用')
                    assert not errors, errors
                    browser.close()
            finally:
                server.should_exit = True
                worker.join(timeout=10)
                listener.close()
    result = {'passed': True, 'checks': checks, 'page_errors': errors,
              'scope': '真实 Chromium 与 FastAPI；Qt 控制和记忆服务使用临时测试数据；不连接真实邮箱或模型'}
    (output / 'result.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), 'utf-8')
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=ROOT / 'tests/_artifacts/browser-ui')
    verify(parser.parse_args().output.resolve())
