"""在临时数据和独立 Chromium 中验证控制台布局与交互。"""
from __future__ import annotations

import argparse
from dataclasses import replace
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
    from app.agents.runtime.trace import TraceRecorder
    from app.agents.llm.token_ledger import TokenLedger
    from app.core.configuration.companion_config import companion_config
    from app.modules.mail.content import parse_message
    from app.modules.notifications.repository import NotificationStore
    from app.core.configuration.pet_settings import SettingsService
    from app.core.configuration.settings_store import SettingsStore
    from app.modules.console import dashboard
    from tests.support.fake_sidecar import FakeSidecar
    from tests.mail.test_mail import mail_bytes

    output.mkdir(parents=True, exist_ok=True)
    checks, errors = [], []
    with tempfile.TemporaryDirectory(prefix='pet-browser-ui-') as temp:
        root = Path(temp)
        (root / 'assets/avatars').mkdir(parents=True)
        shutil.copyfile(ROOT / 'app/modules/console/static/companion-art.jpg', root / 'assets/avatars/test.jpg')
        shutil.copyfile(ROOT / 'app/modules/console/static/companion-art.jpg', root / 'assets/avatars/fish.jpg')
        (root / 'config.yaml').write_text('llm:\n  model: local-test\n  base_url: http://127.0.0.1:1/v1\ncharacter:\n  name: 小汐\nspeech:\n  enabled: false\n', 'utf-8')
        settings = SettingsService(SettingsStore(root / 'settings.json'), project_root=root)
        values = settings.values()
        values.update(renderer='live2d', scale=.6, always_on_top=True, mouse_tracking=True,
                      ui_theme='light', current_voice='小汐 · 日常')
        calls = []
        checked = [False]
        has_reminder = [True]
        selected_avatar = ['assets/avatars/test.jpg']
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
                return {'avatars': [{'path': 'assets/avatars/' + name + '.jpg', 'name': name, 'group': '测试'}
                                    for name in ['test', 'fish']]}

            def update_settings(self, changes):
                values.update(changes)
                return {'ok': True, 'applied': list(changes)}

            def action(self, action, **params):
                calls.append(action)
                if action == 'companion_snapshot':
                    return {'ok': True, 'name': '小汐', 'avatar': selected_avatar[0], 'checked_in': checked[0],
                            'pet': {'level': 12, 'feeling': 86, 'strength': 72, 'strength_food': 64, 'money': 100},
                            'reminders': [{'id': 'test', 'text': '起身喝点水', 'fire_at': reminder_at}] if has_reminder[0] else []}
                if action == 'set_avatar':
                    selected_avatar[0] = params['path']
                    values['bot_avatar_path'] = params['path']
                if action == 'checkin':
                    checked[0] = True
                if action == 'voice_profiles':
                    return {'items': [{'name': name, 'engine': 'edge'}
                                      for name in ['小汐 · 日常', '小汐 · 元气', '系统朗读']] + [
                                          {'name': '大肥鱼', 'engine': 'gptsovits', 'ref_audio': 'voice/大肥鱼/dfy_ref.wav',
                                           'prompt_text': '什么嘛，这么简单的事情，你居然专门跑来问我。'}]}
                return {'ok': True, 'message': '本地测试操作完成'}

        now = int(time.time() * 1000)
        sidecar = FakeSidecar([{'id': str(i), 'text': text, 'kind': 'fact', 'category': 'preference',
                                'status': 'active', 'importance': .8, 'createdAt': now, 'updatedAt': now}
                               for i, text in enumerate(['喜欢春天', '一起散步', '喜欢热茶', '周末看书'])])
        recorder = TraceRecorder(root / 'traces.db')
        for text in ['下雨天适合听什么歌？', '帮我整理一下今天要做的事']:
            rid = recorder.begin_run(text)
            recorder.record(rid, 'tool', {'name': 'add_reminder', 'arguments': {'text': '喝水'}, 'result': '已设置提醒'})
            recorder.end_run(rid, final_answer='先把重要的事做完，再起身喝点水。提醒也已经设好了。', status='success')
        recorder.close()
        pet = {'level': 12, 'feeling': 86, 'strength_food': 64, 'likability': 72, 'exp': 345, 'money': 100}
        (root / 'pet_state.json').write_text(json.dumps(pet), 'utf-8')
        decisions = [{'ts': time.time() - i * 60, 'tool': 'add_reminder', 'decision': '允许执行',
                      'reason': '你让桌宠安排一个喝水提醒。', 'rule': 'test-rule'} for i in range(18)]
        (root / 'companion_log.txt').write_text('\n'.join(json.dumps(d, ensure_ascii=False) for d in decisions) + '\n', 'utf-8')
        job_dir = root / 'voice_out'
        job_dir.mkdir()
        job_file = job_dir / 'test.voicejob.json'
        job_file.write_text(json.dumps({'state': 'pending', 'text': '雨天的小歌', 'stage': '正在转换音色',
                                        'created': time.time(), 'updated': time.time()}), 'utf-8')
        ledger = TokenLedger(root / 'token-usage.jsonl')
        for i in range(24):
            assert ledger.record('整理今天的事', i + 1, 'lightweight', 0,
                                 {'prompt_tokens': 1800, 'completion_tokens': 660, 'total_tokens': 2460,
                                  'cache_hit_tokens': 1200, 'cache_miss_tokens': 600, 'got_real': True},
                                 model='test-model', ts=time.time() - i * 3600)
        store = NotificationStore(root / 'notifications.db')
        notice = store.publish('休息一下', '起身喝水。', category='reminder')
        with patch.object(dashboard, '_project_root', lambda: root), \
             patch.object(dashboard, '_pet_control', lambda *a, **k: Control()), \
             patch.object(dashboard, '_voice_payload', lambda **k: {'tts': {'up': True}, 'rvc': {'weight_ok': True, 'python_ok': True}}), \
             patch('app.modules.mail.service.MailService.sync', lambda self: None), \
             patch('app.core.configuration.companion_config.companion_config', replace(
                 companion_config, persistence=replace(companion_config.persistence, file=str(root / 'pet_state.json')),
                 trace=replace(companion_config.trace, log_file=str(root / 'companion_log.txt')))), \
             patch('app.agents.memory.memory_client._urllib_http', sidecar.handle), \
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
                    has_reminder[0] = False
                    page.evaluate('loadToday()')
                    page.locator('.no-reminders').wait_for()
                    for width in [2048, 1440, 1024, 760, 390]:
                        page.set_viewport_size({'width': width, 'height': 1024})
                        assert page.locator('.today-hero').bounding_box()['height'] < 420
                        assert page.locator('.today-reminder').bounding_box()['height'] < 420
                        assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
                    page.set_viewport_size({'width': 2048, 'height': 1024})
                    page.screenshot(path=output / 'today-no-reminders.png', full_page=True)
                    page.set_viewport_size({'width': 1440, 'height': 1000})
                    checks.append('空提醒首页在 2048/1440/1024/760/390px 下卡片高度正常')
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
                    page.locator('[data-avatar="assets/avatars/fish.jpg"]').click()
                    page.wait_for_function('Array.from(document.querySelectorAll("[data-avatar]")).some(el=>el.dataset.avatar.endsWith("fish.jpg")&&el.getAttribute("aria-pressed")==="true")')
                    page.wait_for_function('document.querySelector("#petPreview img").getAttribute("src").includes("fish.jpg")')
                    assert 'fish.jpg' in page.locator('#sidebarCompanion img').get_attribute('src')
                    checks.append('头像切换后选中状态、角色预览和侧栏立即更新')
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
                    for i in range(67):
                        store.publish('测试通知 ' + str(i), '通知内容 ' * 300, key='perf:' + str(i))
                    page.evaluate('''() => {
                        const originalFetch=window.fetch.bind(window);
                        window.fetch=(url,...args)=>String(url).includes('/api/overview')?
                            new Promise(resolve=>setTimeout(()=>resolve(originalFetch(url,...args)),4000)):originalFetch(url,...args);
                        refresh();
                    }''')
                    started = time.monotonic()
                    store.publish('刚刚到达的消息', '应独立刷新，无需等待慢接口', key='perf:new')
                    page.get_by_text('刚刚到达的消息', exact=True).wait_for(timeout=3000)
                    delay = time.monotonic() - started
                    started = time.monotonic()
                    page.get_by_text('刚刚到达的消息', exact=True).click()
                    page.locator('#inboxDetail h2').get_by_text('刚刚到达的消息', exact=True).wait_for(timeout=1000)
                    click_delay = time.monotonic() - started
                    page.wait_for_function('document.querySelector("#inboxList").children.length===30')
                    assert store.list()['total'] >= 68
                    checks.append(f'67+ 通知且概览接口延迟 4s：新消息 {delay:.2f}s 显示，点击详情 {click_delay:.2f}s')
                    page.screenshot(path=output / 'inbox-many-notifications.png', full_page=True)
                    page.locator('[data-category="email"]').click()
                    page.get_by_text('连接邮箱', exact=True).wait_for()
                    page.screenshot(path=output / 'mail-disconnected.png', full_page=True)
                    checks.append('通知阅读和处理、真实数据库落盘、邮箱未连接页')
                    mail_service = app.state.mail_service
                    account = mail_service.save({'provider': 'qq', 'address': 'test@qq.com', 'password': 'local-ui-test'})['account']
                    raw = mail_bytes('周末的小约定', '周末一起去散步吧。\n\n这是一封隔离验证用的本地邮件。', attachment=True)
                    metadata = parse_message(raw)
                    with mail_service.connection() as conn:
                        conn.execute('INSERT INTO messages VALUES(?,?,?,?,?,?,?,?)',
                                     ('ui-test-mail', account['id'], '1', 1, json.dumps(metadata), raw, None, time.time()))
                    page.evaluate('loadMail()')
                    page.locator('#mailAccountToggle').click()
                    page.locator('[data-mail-id]').first.click()
                    page.get_by_role('button', name='回复邮件', exact=True).wait_for()
                    assert '周末一起去散步吧' in page.locator('.mail-body').inner_text()
                    assert 'Invalid Date' not in page.locator('#mailDetail').inner_text()
                    assert '未提供时间' in page.locator('#mailDetail').inner_text()
                    assert page.locator('.mail-attachments a').count() == 1
                    page.screenshot(path=output / 'mail-connected.png', full_page=True)
                    page.get_by_role('button', name='回复邮件', exact=True).click()
                    page.locator('#mailComposeForm [name="body"]').fill('周末见，这是尚未发送的草稿。')
                    page.locator('#mailComposeClose').click()
                    page.locator('#mailCompose').click()
                    assert '尚未发送的草稿' in page.locator('#mailComposeForm [name="body"]').input_value()
                    page.screenshot(path=output / 'mail-reply.png', full_page=True)
                    page.once('dialog', lambda dialog: dialog.accept())
                    page.locator('#mailDraftClear').click()
                    checks.append('临时数据库中的邮箱阅读、附件、回复与收起后恢复草稿；未发送邮件')
                    page.locator('.tab[data-view="voice"]').click()
                    page.wait_for_selector('.voice-profile-card')
                    assert page.locator('.voice-profile-card').count() == 4
                    page.get_by_role('button', name='选用', exact=True).first.click()
                    assert page.locator('.voice-profile-card.selected').inner_text().startswith('小汐 · 元气')
                    with page.expect_response('**/api/settings/action') as preview:
                        page.get_by_role('button', name='试听一句', exact=True).first.click()
                    assert preview.value.ok
                    assert 'preview_voice' in calls
                    page.locator('#voiceSettingsSave').click()
                    page.wait_for_function('document.querySelector("#voiceSettingsSave").disabled===false')
                    assert values['current_voice'] == '小汐 · 元气'
                    with page.expect_response('**/api/voice/jobs/test') as cancellation:
                        page.get_by_role('button', name='取消合成', exact=True).click()
                    assert cancellation.value.ok
                    assert job_file.with_name(job_file.name + '.cancel').exists()
                    page.locator('.tab[data-view="config"]').click()
                    model = page.locator('[data-set="model_name"]')
                    model.wait_for()
                    model.fill('local-test-updated')
                    page.locator('[data-set="model_api_key"]').fill('local-test-only-key')
                    page.locator('.tab[data-view="voice"]').click()
                    page.locator('.tab[data-view="config"]').click()
                    page.locator('[data-set="model_name"]').wait_for()
                    assert page.locator('[data-set="model_api_key"]').input_value() == 'local-test-only-key'
                    page.locator('#modelSettingsSave').click()
                    page.wait_for_function('document.querySelector("#modelSettingsSave").disabled===false')
                    assert values['model_name'] == 'local-test-updated'
                    checks.append('声音卡片选择、试听请求、分组保存、真实任务取消标记与模型草稿保存')
                    page.locator('.tab[data-view="voice"]').click()
                    page.locator('[data-voice-profile="大肥鱼"]').click()
                    page.locator('#voiceSettingsSave').click()
                    page.wait_for_function('SETTINGS.values.current_voice==="大肥鱼"')
                    assert values['tts_engine'] == 'gptsovits'
                    assert values['gptsovits_ref_audio'] == 'voice/大肥鱼/dfy_ref.wav'
                    assert values['gptsovits_prompt_text'].startswith('什么嘛')
                    checks.append('大肥鱼选用并保存后同时切换本地引擎、参考音频和对应文本')
                    page.locator('[data-set="voice_service_enabled"]').uncheck()
                    page.locator('#voiceSettingsSave').click()
                    page.wait_for_function('SETTINGS.values.voice_service_enabled===false')
                    assert values['voice_service_enabled'] is False
                    assert page.locator('#voicePreviewButton').is_disabled()
                    assert all(page.locator('[data-voice-preview]').nth(i).is_disabled()
                               for i in range(page.locator('[data-voice-preview]').count()))
                    page.screenshot(path=output / 'voice-service-disabled.png', full_page=True)
                    checks.append('语音总开关关闭后持久化 false，试听按钮禁用')
                    page.locator('.tab[data-view="tools"]').click()
                    page.wait_for_selector('.tool-row')
                    page.locator('#toolSearch').fill('添加提醒')
                    assert page.locator('.tool-row').count() == 1
                    page.locator('.tool-info summary').click()
                    assert 'add_reminder' in page.locator('.tool-info').inner_text()
                    page.locator('#toolSearch').fill('找不到的工具-测试')
                    assert page.locator('.tool-row').count() == 0
                    page.locator('#toolSearch').fill('')
                    page.locator('[data-tool-category="voice"]').click()
                    assert page.locator('[data-tool-category="voice"]').get_attribute('aria-pressed') == 'true'
                    page.locator('[data-tool-category="all"]').click()
                    page.locator('.tab[data-view="cost"]').click()
                    page.wait_for_selector('#costTurns tbody tr')
                    assert page.locator('#costKpis .kpi').count() == 3
                    assert page.locator('#costTurns th').count() == 5
                    page.locator('[data-range="7d"]').click()
                    page.locator('[data-range="7d"].active').wait_for()
                    page.locator('[data-cost="requests"]').click()
                    page.locator('[data-cost="spend"]').click()
                    page.locator('.tab[data-view="runs"]').click()
                    page.locator('.run-item').first.click()
                    page.wait_for_selector('.run-reading-title')
                    assert page.locator('.answer').is_visible()
                    assert not page.locator('.run-technical').evaluate('(el)=>el.open')
                    page.locator('.run-technical > summary').click()
                    page.evaluate('renderDetail(state.detail)')
                    assert page.locator('.run-technical').evaluate('(el)=>el.open')
                    page.locator('.run-technical > summary').click()
                    page.locator('.tab[data-view="decision"]').click()
                    page.wait_for_selector('.behavior-item')
                    assert page.locator('.behavior-item').count() == 5
                    page.locator('#decisionList .pager').get_by_role('button', name='下一页').click()
                    assert page.locator('#decisionList .pg-info').inner_text().startswith('6-10')
                    page.locator('#decisionList .pager').get_by_role('button', name='上一页').click()
                    page.locator('.behavior-item details summary').first.click()
                    assert 'test-rule' in page.locator('.behavior-item pre').first.inner_text()
                    page.locator('.tab[data-view="health"]').click()
                    page.wait_for_selector('.service-card')
                    assert page.locator('.service-card').count() == 4
                    assert page.locator('[data-op="backup"]').is_disabled()
                    page.locator('#maintSwitch').check()
                    assert page.locator('[data-op="backup"]').is_enabled()
                    page.locator('#maintSwitch').uncheck()
                    page.locator('#diagnosticsRetry').click()
                    page.wait_for_function('document.querySelector("#diagnosticsRetry").disabled===false')
                    checks.append('工具搜索分类与详情、用量范围和指标、会话回答与展开状态、行为时间线、诊断与维护开关')
                    page.wait_for_selector('#actionToast', state='hidden')
                    for view in ['today', 'settings', 'inbox', 'memory', 'voice', 'cost', 'runs', 'tools', 'decision', 'state', 'config', 'health']:
                        page.locator('.tab[data-view="' + view + '"]').click()
                        if view == 'inbox':
                            page.locator('[data-category="all"]').click()
                        if view == 'memory':
                            page.locator('#memMode [data-mode="list"]').click()
                            page.locator('#memorySearch').fill('')
                            page.locator('#memMode [data-mode="net"]').click()
                        page.wait_for_timeout(400)
                        page.evaluate('scrollTo(0,0)')
                        page.screenshot(path=output / (view + '-light.png'), full_page=True)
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
                    for view in ['voice', 'config', 'health', 'memory', 'tools', 'cost', 'runs', 'decision', 'inbox']:
                        page.locator('.tab[data-view="' + view + '"]').click()
                        page.wait_for_timeout(300)
                        page.evaluate('scrollTo(0,0)')
                        page.screenshot(path=output / (view + '-dark.png'), full_page=True)
                    checks.append('12 个页面 × 4 种宽度无横向溢出、浅深主题')
                    from app.core.qt.dashboard_browser import reuse_dashboard
                    with patch('app.core.qt.dashboard_browser.focus_dashboard'):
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
                    with patch('app.main.open_in_browser', opened.append), patch('app.core.qt.dashboard_browser.focus_dashboard'):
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
