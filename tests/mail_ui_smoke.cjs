// Run with Node.js and jsdom available through NODE_PATH.
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const {JSDOM, VirtualConsole} = require('jsdom');
const root = path.resolve(__dirname, '..');
const errors = [];
const virtualConsole = new VirtualConsole();
virtualConsole.on('jsdomError', e => errors.push(e.message));
const dom = new JSDOM(fs.readFileSync(path.join(root, 'app/modules/console/static/dashboard.html'), 'utf8'), {
  url: 'http://127.0.0.1:8766', runScripts: 'outside-only', virtualConsole,
});
const w = dom.window, d = w.document, requests = [], sent = new Map();
let account = null, readFail = false, postFail = false, delivery = 'sent', holdSend = null;
const original = {id: 'local:7:1', subject: '<img src=x onerror=bad()>', sender: '朋友 <friend@example.com>',
  reply_to: 'Reply <reply@example.com>', date: '今天', body: '<script>bad()</script>\n正文', attachments: [{index: 2, name: '文件.txt', size: 7}]};
w.esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'}[c]));
w.confirm = () => true;
w.api = async url => {
  requests.push([url]);
  if (url === '/api/mail/status') return {configured: !!account, account, syncing: false};
  if (url.startsWith('/api/mail/messages?')) return {items: account ? [original] : [], total: account ? 1 : 0};
  if (url.startsWith('/api/mail/messages/')) return {...original};
  if (url.startsWith('/api/mail/outbox/')) return {...sent.get(decodeURIComponent(url.split('/').at(-1)))};
  throw new Error('Unexpected URL: ' + url);
};
w.fetch = async (url, options) => {
  const fields = JSON.parse(options.body);
  requests.push([url, fields]);
  let data = {ok: true}, status = 200;
  if (url.endsWith('/account')) { account = {provider: fields.provider, address: fields.address}; data.account = account; }
  else if (url.endsWith('/disconnect')) account = null;
  else if (url.endsWith('/test')) data.message = '登录成功，没有发送邮件';
  else if (url.endsWith('/read') && readFail) {status = 502; data.detail = '本地已读保存失败';}
  else if (url.endsWith('/send')) {
    if (postFail) throw new Error('Connection lost');
    sent.set(fields.request_id, {...fields, id: fields.request_id, state: delivery, created: 1});
    data.id = fields.request_id;
    if (holdSend) await holdSend;
  }
  return {ok: status === 200, status, json: async () => data};
};
const settle = async () => { for (let i = 0; i < 12; i++) await new Promise(resolve => setImmediate(resolve)); };
const click = async id => {d.getElementById(id).click(); await settle();};
const input = (form, name, value) => {
  form.elements[name].value = value;
  form.elements[name].dispatchEvent(new w.Event('input', {bubbles: true}));
};
const submit = async form => {form.dispatchEvent(new w.Event('submit', {bubbles: true, cancelable: true})); await settle();};
const numberOfSends = () => requests.filter(([url]) => url === '/api/mail/send').length;

(async () => {
  vm.runInContext(fs.readFileSync(path.join(root, 'app/modules/console/static/mail.js'), 'utf8'), dom.getInternalVMContext());
  w.initMail();
  await w.loadMail();
  assert(d.getElementById('mailCompose').disabled);
  const accountForm = d.getElementById('mailAccountForm');
  input(accountForm, 'address', 'pet@qq.com');
  input(accountForm, 'password', 'local-test-code');
  await submit(accountForm);
  assert.equal(accountForm.elements.password.value, '');
  assert(!d.getElementById('mailCompose').disabled);
  await click('mailTest');
  assert.equal(numberOfSends(), 0);
  accountForm.elements.provider.value = 'custom';
  accountForm.elements.provider.dispatchEvent(new w.Event('change'));
  assert.equal(d.getElementById('mailCustom').hidden, false);
  await w.openMail(original.id);
  assert.equal(d.querySelectorAll('#mailDetail script, #mailDetail img').length, 0);
  assert(d.querySelector('#mailDetail a[download]').href.includes('/attachments/2'));
  original.body_html = '<table><tr><td>保留排版的正文</td></tr></table>';
  await w.openMail(original.id);
  const preview = d.querySelector('#mailDetail iframe');
  assert.equal(preview.getAttribute('sandbox'), '');
  assert(preview.srcdoc.includes('<table>') && preview.srcdoc.includes("default-src 'none'"));
  delete original.body_html;
  readFail = true;
  await w.openMail(original.id);
  assert(d.querySelector('#mailDetail .mail-body').textContent.includes('正文'));
  assert(d.getElementById('mailAccountResult').textContent.includes('已读状态未保存'));
  await click('mailReply');
  const form = d.getElementById('mailComposeForm');
  assert.equal(form.elements.recipient.value, 'reply@example.com');
  assert(form.elements.subject.value.startsWith('Re:'));
  input(form, 'body', '保留的回复');
  await click('mailComposeClose');
  await click('mailCompose');
  assert.equal(form.elements.body.value, '保留的回复');
  let release;
  holdSend = new Promise(resolve => {release = resolve;});
  await submit(form);
  await submit(form);
  assert.equal(numberOfSends(), 1);
  assert(d.getElementById('mailSend').disabled);
  input(form, 'body', '等待发送期间写的新内容');
  release(); holdSend = null;
  await settle();
  assert.equal(form.elements.body.value, '等待发送期间写的新内容');
  assert(!d.getElementById('mailSend').disabled);
  await submit(form);
  assert.equal(numberOfSends(), 2);
  const ids = requests.filter(([url]) => url === '/api/mail/send').map(([, fields]) => fields.request_id);
  assert.notEqual(ids[0], ids[1]);
  assert.equal(form.elements.body.value, '');
  assert(d.getElementById('mailSendResult').textContent.includes('服务器已接收'));
  await click('mailCompose');
  input(form, 'recipient', 'friend@example.com');
  input(form, 'subject', '发送失败测试');
  input(form, 'body', '不能丢失的正文');
  delivery = 'failed';
  await submit(form);
  assert.equal(form.elements.body.value, '不能丢失的正文');
  assert(!d.getElementById('mailSend').disabled);
  delivery = 'unknown';
  await submit(form);
  assert(d.getElementById('mailSend').disabled);
  const count = numberOfSends();
  await submit(form);
  assert.equal(numberOfSends(), count);
  await click('mailCompose');
  input(form, 'recipient', 'friend@example.com');
  input(form, 'subject', '网络中断测试');
  input(form, 'body', '网络失败保留');
  postFail = true;
  await submit(form);
  assert(d.getElementById('mailSend').disabled);
  assert.equal(form.elements.body.value, '网络失败保留');
  assert(d.getElementById('mailSendResult').textContent.includes('请求结果不确定'));
  await click('mailDraftClear');
  await click('mailDisconnect');
  assert(d.getElementById('mailCompose').disabled);
  assert.deepEqual(errors, []);
  console.log('Mail DOM checks passed: account, credential clearing, test login, MIME escaping, attachments, read failure, reply, draft retention, double submit, edits while sending, second message, failed/unknown/network outcomes, disconnect.');
})().catch(e => {console.error(e); process.exitCode = 1;}).finally(() => w.close());
