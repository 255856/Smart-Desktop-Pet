// Run with jsdom on NODE_PATH. Uses synthetic responses and an in-memory DOM.
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const {JSDOM} = require('jsdom');
const root = path.resolve(__dirname, '../..');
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
w.renderIllustrations = w.renderL2dModels = w.renderL2dScenes = w.renderL2dActions = () => {};
w.api = async url => {assert.equal(url,'/api/today?compact=true');return JSON.parse(JSON.stringify(snapshot));};
w.fetch = async (url, options) => {
  uploads.push({url, options});
  snapshot.avatar = 'assets/avatars/uploads/selected.png';
  snapshot.avatar_revision = '2';
  return {ok:true,json:async()=>({ok:true,path:snapshot.avatar})};
};
const context = dom.getInternalVMContext();
vm.runInContext(fs.readFileSync(path.join(root, 'app/modules/console/static/companion.js'), 'utf8'), context);
const renderVoiceProfiles = w.renderVoiceProfiles;
w.renderVoiceProfiles = () => {};
w.companionToast = message => notices.push(message);
const settings = fs.readFileSync(path.join(root, 'app/modules/console/static/pages/settings.js'), 'utf8');
const start = settings.indexOf('function renderSettings(){');
const end = settings.indexOf('/* ---- Live2D：模型', start);
assert(start > 0 && end > start);
const secretStart = settings.indexOf('function secretFieldHtml(opts){');
const secretEnd = settings.indexOf('function _setRowControl(item, value, gate){', secretStart);
assert(secretStart > 0 && secretEnd > secretStart);
vm.runInContext(settings.slice(secretStart, secretEnd), context);
vm.runInContext(settings.slice(settings.indexOf('function _rowGateReason(item){'), secretStart), context);
vm.runInContext(settings.slice(secretEnd, start), context);
vm.runInContext(settings.slice(start, end), context);
const draftStart = settings.indexOf('function _collectSettings(');
const draftEnd = settings.indexOf('async function loadSettings(note){', draftStart);
assert(draftStart > 0 && draftEnd > draftStart);
vm.runInContext(settings.slice(draftStart, draftEnd), context);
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
  assert(!d.querySelector('[data-companion="open_chat"]').disabled);
  snapshot.reminders=[{text:'后一个',fire_at:Date.now()/1000+7200},
                      {text:'<早一点>',fire_at:Date.now()/1000+1200}];
  await w.loadToday();
  const reminders=d.querySelector('.today-reminder').textContent;
  assert(reminders.includes('<早一点>') && reminders.indexOf('后一个')>reminders.indexOf('<早一点>'));
  const checkin=d.querySelector('[data-companion="checkin"]');
  checkin.focus();
  snapshot.pet.feeling=77;
  await w.loadToday();
  assert.equal(d.activeElement,checkin);
  assert.equal(d.querySelector('[role=meter][aria-label="心情"]').getAttribute('aria-valuenow'),'77');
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
  // 点击眼睛只显示密钥；查看原值不能变成一项未保存的设置。
  const holder = d.createElement('div');
  holder.innerHTML = w.secretFieldHtml({id:'set_model_api_key',dataSet:'model_api_key',source:'settings'});
  d.body.appendChild(holder);
  const keyInput = d.getElementById('set_model_api_key');
  const eye = holder.querySelector('[data-secret-eye]');
  w.SETTINGS.values.model_api_key = '******rent';
  w.api = async url => {assert.equal(url,'/api/settings/secret?key=model_api_key');return {ok:true,value:'sk-current'};};
  await w.toggleSecretEye(eye);
  assert.equal(keyInput.type,'text');
  assert.equal(keyInput.value,'sk-current');
  w.captureSettingsDraft(keyInput);
  assert(!Object.hasOwn(w.SETTINGS.draft,'model_api_key'));
  keyInput.value='sk-updated';
  w.captureSettingsDraft(keyInput);
  assert.equal(w.SETTINGS.draft.model_api_key,'sk-updated');
  // 桌宠页的保存和放弃操作都只处理本页草稿。
  w.SETTINGS.schema=[
    {key:'model_api_key',group:'模型',type:'secret'},
    {key:'tts_engine',group:'语音'},
    {key:'notifications',group:'界面'},
    {key:'window_scale',group:'外观'},
  ];
  Object.assign(w.SETTINGS.draft,{tts_engine:'xiaomi',notifications:false});
  w.updateSettingsDirtyCount();
  assert.equal(d.querySelector('#settingsReload').textContent,'重新读取');
  assert(d.querySelector('#settingsSave').disabled);
  w.SETTINGS.draft.window_scale=.5;
  w.updateSettingsDirtyCount();
  assert.match(d.querySelector('#settingsDirtyCount').textContent,/1 项/);
  assert(!d.querySelector('#settingsSave').disabled);
  w.confirm=()=>false;
  await w.reloadPetSettings();
  assert.equal(w.SETTINGS.draft.window_scale,.5);
  w.confirm=()=>true;
  await w.reloadPetSettings();
  assert.deepEqual(w.SETTINGS.draft,{model_api_key:'sk-updated',tts_engine:'xiaomi',notifications:false});
  w.SETTINGS.connected=false;
  w.SETTINGS.draft.window_scale=.6;
  w.updateSettingsDirtyCount();
  assert(d.querySelector('#settingsSave').disabled);
  w.SETTINGS.connected=true;
  w.SETTINGS.schema=['max_fps','live2d_idle_fps'].map(key=>({key,group:'帧时长',type:'int',min:5,max:60}));
  Object.assign(w.SETTINGS.values,{max_fps:24,live2d_idle_fps:12});
  w.SETTINGS.draft={};
  w.renderSettings();
  const limit=d.querySelector('#set_max_fps');
  limit.value=8;
  w.captureSettingsDraft(limit);
  assert.match(d.querySelector('#idleFpsHint').textContent,/8 帧/);
  assert.equal(d.querySelector('#set_live2d_idle_fps').value,'12');
  limit.value=24;
  w.captureSettingsDraft(limit);
  assert(!d.querySelector('#idleFpsHint').textContent.includes('上限为 8 帧'));
  assert.equal(Object.keys(w.SETTINGS.draft).length,0);

  // 切换供应商只展示对应的设置，克隆音色不应把小米引擎改回本地。
  w.SETTINGS.schema=[
    {key:'tts_engine',label:'引擎',type:'str',group:'语音',options:['edge','xiaomi','openai']},
    {key:'xiaomi_api_key',label:'小米密钥',type:'secret',group:'语音',only_engine:'xiaomi'},
    {key:'xiaomi_model',label:'小米模型',type:'str',group:'语音',only_engine:'xiaomi',suggestions:['mimo-v2.5-tts-voiceclone']},
    {key:'openai_tts_api_key',label:'兼容接口密钥',type:'secret',group:'语音',only_engine:'openai'},
  ];
  w.SETTINGS.draft={tts_engine:'xiaomi'};
  w.SETTINGS.values.xiaomi_api_key='******cret';
  w.renderSettings();
  assert(d.querySelector('#set_xiaomi_api_key'));
  assert(!d.querySelector('#set_openai_tts_api_key'));
  assert.equal(d.querySelector('#set_xiaomi_api_key').value,'');
  assert.equal(d.querySelector('#set_xiaomi_api_key').placeholder,'••••••••');
  assert.equal(d.querySelector('#set_xiaomi_api_key').dataset.configured,'true');
  assert(d.querySelector('#set_xiaomi_model_options option'));
  w.selectVoiceProfile({name:'大肥鱼',engine:'gptsovits',ref_audio:'voice/fish.wav',prompt_text:'参考文本'});
  assert.equal(w.SETTINGS.draft.tts_engine,'xiaomi');
  assert.equal(w.SETTINGS.draft.xiaomi_model,'mimo-v2.5-tts-voiceclone');
  assert.equal(w.SETTINGS.draft.xiaomi_ref_audio,'voice/fish.wav');
  w.SETTINGS.draft.tts_engine='openai';
  w.renderSettings();
  assert(!d.querySelector('#set_xiaomi_api_key'));
  assert(d.querySelector('#set_openai_tts_api_key'));
  // 本地参考音色在小米下可选用克隆，在平台音色 ID 服务下不能误标为已选用。
  vm.runInContext('voiceProfiles=[{name:"大肥鱼",engine:"gptsovits",ref_audio:"voice/fish.wav"}]', context);
  renderVoiceProfiles();
  assert(!d.querySelector('.voice-profile-card.selected'));
  assert(d.querySelector('[data-voice-preview]').disabled);
  assert.equal(d.querySelector('[data-voice-profile]').textContent,'使用平台音色 ID');
  w.SETTINGS.draft.tts_engine='xiaomi';
  w.SETTINGS.draft.xiaomi_model='mimo-v2.5-tts';
  renderVoiceProfiles();
  assert(!d.querySelector('[data-voice-profile]').disabled);
  assert(d.querySelector('.voice-profile-card p').textContent.includes('小米云端克隆'));
  w.SETTINGS.draft.xiaomi_model='mimo-v2.5-tts-voiceclone';
  renderVoiceProfiles();
  assert(d.querySelector('.voice-profile-card.selected'));
  assert(!d.querySelector('[data-voice-preview]').disabled);
  w.SETTINGS.draft.xiaomi_ref_audio='custom-reference.wav';
  renderVoiceProfiles();
  assert(d.querySelector('.voice-profile-card.selected'));
  assert(d.querySelector('.voice-profile-card p').textContent.includes('自定义参考'));
  assert(d.querySelector('[data-voice-profile]').disabled);
  w.TOOL_NAME={};
  w.paged=arr=>arr;
  w.pagerBar=()=>"";
  w.kpi=w.barRow=w.pct=()=>"";
  vm.runInContext(fs.readFileSync(path.join(root,'app/modules/console/static/pages/tools.js'),'utf8'),context);
  const inventory={count:3,tools:[
    {name:'medium',risk_level:2,requires_confirmation:false,allowlisted:true},
    {name:'special',risk_level:1,requires_confirmation:true,allowlisted:true},
    {name:'blocked',risk_level:3,requires_confirmation:true,allowlisted:false},
  ]};
  w.renderTools(inventory,{available:true});
  assert.equal(d.querySelectorAll('#toolTable tr').length,0);
  assert.equal(d.querySelectorAll('.tool-row > .warn').length,2);
  assert(d.querySelector('#toolCatalog').textContent.includes('需确认'));
  const detail=d.querySelector('.tool-info');
  detail.open=true;
  w.renderToolCatalog(inventory);
  assert(d.querySelector('.tool-info').open);
  d.querySelector('#toolSearch').value='medium';
  w.renderToolCatalog(inventory);
  assert.equal(d.querySelectorAll('.tool-row > .warn').length,0);
  assert.match(d.querySelector('#toolMatches').textContent,/1/);
  const stats=d.querySelector('#toolDetails');
  const toggled=new Promise(resolve=>stats.addEventListener('toggle',resolve,{once:true}));
  stats.open=true;
  await toggled;
  assert.equal(d.querySelectorAll('#toolTable tbody tr').length,3);
  assert.equal(d.querySelectorAll('.tool-row').length,1);
  console.log('Companion DOM checks passed: avatars, scoped drafts, frame limits and on-demand tool stats.');
})().catch(error=>{console.error(error);process.exitCode=1;}).finally(()=>w.close());
