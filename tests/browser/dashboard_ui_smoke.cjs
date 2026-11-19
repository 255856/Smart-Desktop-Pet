// Load the real page's scripts in their declared order; all I/O remains in memory.
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const {JSDOM, VirtualConsole} = require('jsdom');
const root = path.resolve(__dirname, '../..');
const staticDir = path.join(root, 'app/modules/console/static');
const read = file => fs.readFileSync(path.join(staticDir, file), 'utf8');
const issues = [];
const consoleCapture = new VirtualConsole();
consoleCapture.on('jsdomError', e => issues.push(e.message));
const html = read('dashboard.html').replace('__MEM_MAX_NODES__', '220');
const dom = new JSDOM(html, {
  url: 'http://127.0.0.1:8766/#runs', runScripts: 'outside-only',
  pretendToBeVisual: true, virtualConsole: consoleCapture,
});
const w = dom.window, d = w.document, context = dom.getInternalVMContext();
w.matchMedia = () => ({matches:false, addEventListener(){}});
w.HTMLCanvasElement.prototype.getContext = () => null;
w.WebSocket = class { static OPEN = 1; close(){} send(){} };
w.setInterval = () => 0;
w.scrollTo = () => {};
w.HTMLDialogElement.prototype.showModal = function(){this.setAttribute('open','');};
w.HTMLDialogElement.prototype.close = function(){this.removeAttribute('open');};
const requests=[], confirms=[];
let stateValues={feeling:80,level:1,exp:0};
w.confirm = text => {confirms.push(text);return true;};
const overview = {cards:Array.from({length:8}, (_,i) => ({label:'指标'+i,value:i}))};
w.fetch = async (url,options={}) => ({ok:true, json:async () => {
  requests.push({url,options});
  if(url.startsWith('/api/maintenance/state')){
    if(options.method==='POST')Object.assign(stateValues,JSON.parse(options.body).changes);
    return {ok:true,version:1,fields:[{key:'feeling',label:'心情',min:0,max:100,step:.1},{key:'level',label:'等级',min:1,max:10,step:1}],values:stateValues};
  }
  if(url === '/api/overview') return overview;
  if(url.startsWith('/api/runs')) return [];
  if(url === '/api/today') return {pet:{},inbox:{counts:{}},runs:[]};
  if(url === '/api/mail/status') return {configured:false};
  return {};
}});
for(const link of d.querySelectorAll('link[rel="stylesheet"]')) {
  if(link.getAttribute('href') === '/static/theme.css') continue;
  const style = d.createElement('style');
  style.textContent = read(link.getAttribute('href').replace('/static/', ''));
  link.replaceWith(style);
}
for(const script of d.querySelectorAll('script[src]')) {
  const name = script.getAttribute('src').replace('/static/', '');
  vm.runInContext(read(name), context, {filename:name});
}

(async () => {
  try {
    await new Promise(resolve => setImmediate(resolve));
    w.renderCards(overview);
    const stats = d.querySelector('#stats'), runs = d.querySelector('#view-runs');
    assert.equal(stats.closest('.view'), runs);
    assert.equal(stats.hidden, false);
    assert(stats.compareDocumentPosition(runs.querySelector('.sessions')) & w.Node.DOCUMENT_POSITION_FOLLOWING);
    assert.notEqual(w.getComputedStyle(stats).display, 'none');
    assert.equal(stats.children.length, 8);
    [...stats.children].forEach((card,i) => assert.equal(w.getComputedStyle(card).display === 'none', i >= 4));
    d.body.dataset.view = 'today';
    assert.equal(w.getComputedStyle(stats).display, 'none');
    d.body.dataset.view = 'runs';

    vm.runInContext('state.runs=Array.from({length:20},(_,i)=>({id:i+1,goal:"会话"+i,status:i%2?"failed":"success"}));renderRunList();', context);
    const list = d.querySelector('#runList');
    list.scrollTop = 180;
    w.renderRunList();
    assert.equal(list.scrollTop, 180);
    // 数量不变但内容换了，不能误认为同一批可见会话。
    vm.runInContext('state.runs[0].id=999;renderRunList();', context);
    assert.equal(list.scrollTop, 0);
    list.scrollTop = 120;
    w.goPage('runs', 2);
    assert.equal(list.scrollTop, 0);

    const filters = [...d.querySelectorAll('#filters [data-f]')];
    assert.equal(filters.length, 5);
    filters.forEach(b => {assert.equal(b.tagName,'BUTTON');assert(b.hasAttribute('aria-pressed'));});
    const success = filters.find(b => b.dataset.f === 'success');
    success.click();
    filters.forEach(b => assert.equal(b.getAttribute('aria-pressed'), String(b === success)));
    assert(d.querySelector('#search').getAttribute('aria-label'));
    assert.equal(d.querySelector('.view.active').id, 'view-runs');
    vm.runInContext('state.runs=[{id:"chat",goal:"正常对话",status:"chat"},{id:"error",goal:"模型失败",status:"provider_error"}];renderRunList()',context);
    assert(d.querySelector('#runList').textContent.includes('正常对话'));
    filters.find(b=>b.dataset.f==='failed').click();
    assert(d.querySelector('#runList').textContent.includes('模型失败'));
    assert(!d.querySelector('#runList').textContent.includes('正常对话'));
    const maint=d.querySelector('#maintSwitch'), edit=d.querySelector('[data-op="state"]');
    assert(edit.disabled);
    maint.checked=true;maint.dispatchEvent(new w.Event('change'));
    assert(!edit.disabled);
    edit.click();
    for(let i=0;i<8;i++)await new Promise(resolve=>setImmediate(resolve));
    assert.equal(confirms.length,2);
    assert(confirms[0].includes('游玩体验'));
    assert(d.querySelector('#stateEditor').open);
    d.querySelector('[data-state-key="feeling"]').value='95';
    d.querySelector('#stateEditorForm').dispatchEvent(new w.Event('submit',{cancelable:true}));
    for(let i=0;i<8;i++)await new Promise(resolve=>setImmediate(resolve));
    assert.equal(stateValues.feeling,95);
    const write=requests.find(r=>r.options.method==='POST'&&r.url.includes('/api/maintenance/state'));
    assert.deepEqual(JSON.parse(write.options.body).changes,{feeling:95});
    assert(d.querySelector('#stateEditorResult').textContent.includes('已保存'));
    d.querySelector('#stateEditorClose').click();assert(!d.querySelector('#stateEditor').open);
    assert.deepEqual(issues, []);
    console.log('dashboard DOM: script order, overview, scroll and keyboard controls OK');
  } finally {
    dom.window.close();
  }
})().catch(e => {console.error(e);process.exitCode=1;});
