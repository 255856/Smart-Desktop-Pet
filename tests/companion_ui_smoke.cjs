// Run with jsdom on NODE_PATH. Uses synthetic responses and an in-memory DOM.
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const {JSDOM} = require('jsdom');
const root = path.resolve(__dirname, '..');
const html = fs.readFileSync(path.join(root, 'app/modules/console/static/dashboard.html'), 'utf8');
const dom = new JSDOM(html, {url:'http://127.0.0.1:8766', runScripts:'outside-only', pretendToBeVisual:true});
const w = dom.window, d = w.document;
let snapshot = {connected:true, character:'大肥鱼', avatar:'assets/avatars/uploads/first.png', avatar_revision:'1',
                pet:{level:3, feeling:80}, inbox:{counts:{unread:0}}, runs:[]};
const uploads = [], notices = [];
w.esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'}[c]));
w.$ = selector => d.querySelector(selector);
w.icon = () => '';
w.fmtNum = String;
w.SETTINGS = {schema:[], values:{}, appearance:{}, avatars:[], draft:{}};
w.updateSettingsDirtyCount = () => {};
w.renderL2dModels = w.renderL2dScenes = w.renderL2dActions = () => {};
w.api = async url => {assert.equal(url,'/api/today');return JSON.parse(JSON.stringify(snapshot));};
w.fetch = async (url, options) => {
  uploads.push({url, options});
  snapshot.avatar = 'assets/avatars/uploads/selected.png';
  snapshot.avatar_revision = '2';
  return {ok:true,json:async()=>({ok:true,path:snapshot.avatar})};
};
const context = dom.getInternalVMContext();
vm.runInContext(fs.readFileSync(path.join(root, 'app/modules/console/static/companion.js'), 'utf8'), context);
w.renderVoiceProfiles = () => {};
w.companionToast = message => notices.push(message);
const start = html.indexOf('function renderSettings(){');
const end = html.indexOf('/* ---- Live2D：模型', start);
assert(start > 0 && end > start);
vm.runInContext(html.slice(start, end), context);
w.loadSettings = async () => {
  w.SETTINGS.values.bot_avatar_path = snapshot.avatar;
  w.SETTINGS.avatars = [{path:snapshot.avatar,name:'上传头像',group:'上传'}];
  w.renderSettings();
};
const settle = async () => {for(let i=0;i<12;i++)await new Promise(resolve=>setImmediate(resolve));};
(async () => {
  await w.loadToday();
  const first = d.querySelector('.today-portrait img').src;
  assert(first.includes('first.png') && first.endsWith('&v=1'));
  assert.equal(d.querySelector('#sidebarCompanion img').src, first);
  // A fixed file path with changed content must still produce a new image URL.
  snapshot.avatar_revision = 'next';
  await w.loadToday(true);
  assert(d.querySelector('.today-portrait img').src.endsWith('&v=next'));
  w.renderSettings();
  const input = d.getElementById('avatarUpload');
  Object.defineProperty(input,'files',{value:[new w.File(['synthetic'], 'avatar.jpg', {type:'image/jpeg'})]});
  input.dispatchEvent(new w.Event('change',{bubbles:true}));
  await settle();
  assert.equal(uploads.length,1);
  assert.equal(uploads[0].url,'/api/avatar');
  assert.equal(uploads[0].options.method,'POST');
  assert(notices.includes('头像已更新'));
  assert(d.querySelector('.today-portrait img').src.includes('selected.png'));
  assert.equal(d.querySelector('#sidebarCompanion img').src,d.querySelector('.today-portrait img').src);
  assert(d.querySelector('[data-avatar].on'));
  console.log('Companion DOM checks passed: today/sidebar avatar, same-path revision, upload and selection refresh.');
})().catch(error=>{console.error(error);process.exitCode=1;}).finally(()=>w.close());
