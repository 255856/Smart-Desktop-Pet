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
let graphAttempts=0;
w.HTMLCanvasElement.prototype.getContext = type => {
  if(type==='webgl')graphAttempts++;
  return null;
};
w.WebSocket = class { static OPEN = 1; close(){} send(){} };
const intervals = new Map();
let nextInterval=0;
w.setInterval = (run,ms) => {intervals.set(++nextInterval,{run,ms});return nextInterval;};
w.clearInterval = id => intervals.delete(id);
const inboxPolls=()=>[...intervals.values()].filter(item=>item.ms===1000);
w.scrollTo = () => {};
w.HTMLDialogElement.prototype.showModal = function(){this.setAttribute('open','');};
w.HTMLDialogElement.prototype.close = function(){this.removeAttribute('open');};
const requests=[], confirms=[];
let activeRun={id:'a',goal:'取照片',status:'running',alive:true,started_at:1700000000};
let stateValues={feeling:80,level:1,exp:0};
w.confirm = text => {confirms.push(text);return true;};
const overview = {cards:Array.from({length:8}, (_,i) => ({label:'指标'+i,value:i}))};
w.fetch = async (url,options={}) => ({ok:true, json:async () => {
  requests.push({url,options});
  if(url==='/api/settings/action') return {ok:true};
  if(url.startsWith('/api/maintenance/state')){
    if(options.method==='POST')Object.assign(stateValues,JSON.parse(options.body).changes);
    return {ok:true,version:1,fields:[{key:'feeling',label:'心情',min:0,max:100,step:.1},{key:'level',label:'等级',min:1,max:10,step:1}],values:stateValues};
  }
  if(url === '/api/overview?runs_only=true') return {cards:overview.cards.slice(0,4),stats:{}};
  if(url==='/api/runs/a') return {...activeRun,events:[{seq:0,kind:'text',payload:{accumulated:'四点'}}],events_next_offset:1};
  if(url==='/api/runs/a?event_offset=1') return {...activeRun,events:[{seq:1,kind:'finish',payload:{}}]};
  if(url.startsWith('/api/companion?')) return {
    decisions:[{ts:1700000000,mood:'HIGH',tool:'提醒',decision:'允许'}],
    outcomes:[{ts:1700000002,level_before:2,level_after:3},{ts:1700000001,level_before:1,level_after:2}],
  };
  if(url.startsWith('/api/runs?')) return [{id:'a',goal:activeRun.goal,status:activeRun.status,alive:true}];
  if(url === '/api/today?compact=true') return {pet:{},inbox:{counts:{}},runs:[]};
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
    assert.equal(d.querySelector('#stats').children.length,4);
    assert(requests.some(r=>r.url==='/api/runs?limit=100&compact=true'));
    assert(!requests.some(r=>['/api/overview','/api/stats'].includes(r.url)));
    assert.equal(graphAttempts,0);
    await w.selectRun('a');
    activeRun={...activeRun,status:'success',final_answer:'四点半去取照片。'};
    await w.refresh();
    const answer=d.querySelector('#detailPanel .answer');
    assert.equal(answer.textContent.trim(),activeRun.final_answer);
    assert(!requests.some(r=>r.url.startsWith('/api/companion')));
    const execution=d.querySelector('#detailPanel .run-technical');
    assert(!execution.querySelector('pre'));
    const expanded=new Promise(resolve=>execution.addEventListener('toggle',resolve,{once:true}));
    execution.open=true;
    await expanded;
    await new Promise(resolve=>setImmediate(resolve));
    assert.equal(execution.querySelectorAll('.raw-event').length,1);
    assert.equal(requests.filter(r=>r.url.startsWith('/api/companion')).length,1);
    const feedback=execution.querySelector('#runCompanionBlock').textContent;
    assert(feedback.includes('心情 高')&&feedback.includes('Lv.1→3'));
    await w.refresh();
    assert.equal(d.querySelector('#detailPanel .answer'),answer);
    assert(execution.open);
    assert.equal(requests.filter(r=>r.url==='/api/runs/a').length,2);
    execution.querySelector('details[data-raw="events"]').open=true;
    const reloaded=new Promise(resolve=>{
      function onToggle(e){
        if(e.target.matches('.run-technical')&&e.target!==execution){
          d.removeEventListener('toggle',onToggle,true);
          resolve();
        }
      }
      d.addEventListener('toggle',onToggle,true);
    });
    await execution.querySelector('#moreRunEvents').onclick();
    assert(d.querySelector('.run-technical').open);
    await reloaded;
    assert.equal(d.querySelectorAll('.run-technical .raw-event').length,2);
    assert(d.querySelector('.run-technical details[data-raw="events"]').open);
    assert(!d.querySelector('#moreRunEvents'));
    assert.equal(requests.filter(r=>r.url.startsWith('/api/companion')).length,1);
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
    w.navigatePage('today');
    await new Promise(resolve=>setImmediate(resolve));
    requests.length=0;
    await w.refresh();
    assert.deepEqual(requests.map(r=>r.url),['/api/today?compact=true']);
    assert.equal(d.querySelector('[aria-current="page"]').dataset.tab,'today');
    assert.equal(d.querySelectorAll('[data-companion="open_chat"]').length,1);
    assert(d.querySelector('[data-companion="open_chat"]').disabled);
    assert.equal(inboxPolls().length,0);
    w.navigatePage('inbox');
    await new Promise(resolve=>setImmediate(resolve));
    assert(!d.querySelector('[data-companion="open_chat"]').disabled);
    assert.equal(d.title,'收件箱 · 桌宠手账');
    assert.equal(inboxPolls().length,1);
    requests.length=0;
    await inboxPolls()[0].run();
    assert.equal(requests.filter(r=>r.url.startsWith('/api/inbox?')).length,1);
    Object.defineProperty(d,'hidden',{configurable:true,value:true});
    d.dispatchEvent(new w.Event('visibilitychange'));
    assert.equal(inboxPolls().length,0);
    Object.defineProperty(d,'hidden',{configurable:true,value:false});
    d.dispatchEvent(new w.Event('visibilitychange'));
    assert.equal(inboxPolls().length,1);
    w.navigatePage('memory');
    await new Promise(resolve=>setImmediate(resolve));
    assert.equal(inboxPolls().length,0);
    assert.equal(graphAttempts,1);
    d.querySelector('#memNetEmpty button').click();
    assert(d.querySelector('#memListWrap').classList.contains('active'));
    d.querySelector('#memMode [data-mode="net"]').click();
    assert.equal(graphAttempts,1);
    w.navigatePage('state');
    await new Promise(resolve=>setImmediate(resolve));
    requests.length=0;
    await w.refreshCompanion();
    assert.deepEqual(requests.map(r=>r.url),['/api/state']);
    vm.runInContext(`SETTINGS.editing="";
      SETTINGS.appearance={available:true,scenes:[
        {id:"thinking",title:"AI 思考中",group:"状态",bundle:{emotion:"问号",motion:"fed",toggles:["耳机"]}},
        {id:"wake",title:"醒来",group:"状态",bundle:{motion:"cheerful"}}],
        groups:[{kind:"emotion",items:[["问号","问号"]]},{kind:"category",id:"gear",items:[["耳机","耳机"]]}],
        sceneMotions:[{id:"thinking",name:"翻看星图"},{id:"fed",name:"捧杯喝一口"},{id:"cheerful",name:"摇动金铃"}]};
      renderL2dScenes();`,context);
    const selected=()=>d.querySelector('[data-bd="motion"]:checked').value;
    assert(!d.querySelector('[data-bd="motion"]'));
    d.querySelector('[data-scene-edit="thinking"]').click();
    assert.equal(selected(),"fed");
    const pick=d.querySelector('[data-bd="motion"][value="cheerful"]');
    assert(pick.closest('label').textContent.includes('摇动金铃'));
    requests.length=0;
    pick.click();
    assert.equal(selected(),"cheerful");
    assert.equal(requests.length,0);
    d.querySelector('[data-bd-preview="scene:thinking"]').click();
    await new Promise(resolve=>setImmediate(resolve));
    const preview=JSON.parse(requests[0].options.body);
    assert.equal(preview.action,"live2d_preview");
    assert.equal(preview.params.scene_id,"thinking");
    assert.equal(preview.params.bundle.motion,"cheerful");
    assert(!requests.some(r=>r.url==='/api/settings'));
    assert.equal(vm.runInContext('SETTINGS.editing',context),'scene:thinking');
    d.querySelector('[data-bd-cancel]').click();
    d.querySelector('[data-scene-edit="wake"]').click();
    assert.equal(selected(),"cheerful");
    d.querySelector('[data-scene-edit="thinking"]').click();
    assert.equal(selected(),"fed");
    d.querySelector('[data-bd="motion"][value="none"]').click();
    assert.equal(selected(),"none");
    d.querySelector('[data-bd="motion"][value="cheerful"]').click();
    d.querySelector('[data-bd-save="scene:thinking"]').click();
    await new Promise(resolve=>setImmediate(resolve));
    const save=JSON.parse(requests[1].options.body);
    assert.equal(save.action,"live2d_scene_save");
    assert.deepEqual(save.params,preview.params);
    assert.equal(save.params.bundle.emotion,"问号");
    assert.deepEqual(save.params.bundle.toggles,["耳机"]);
    // 新建和改绑必须传原始动作 ID，动作、时长与触发键一起保存。
    const showBindings=actions=>vm.runInContext(`SETTINGS.appearance={
      available:true,scenes:[{id:"thinking",group:"状态",title:"思考"}],
      actions:${JSON.stringify(actions)},hooks:[{key:"",label:"仅手动"},{key:"jump",label:"跳跃"}],
      groups:[],sceneMotions:[{id:"voice_wake",name:"侧耳倾听"}]};
      renderL2dScenes();renderL2dActions();`,context);
    showBindings([]);
    d.querySelector('[data-binding-group="工具与模型"]').click();
    d.querySelector('[data-bind-hook="jump"]').click();
    assert.equal(d.querySelector('[data-act="hook"]').value,"jump");
    d.querySelector('input[data-bd="motion"][value="voice_wake"]').click();
    d.querySelector('input[data-bd="hold_ms"]').value="3400";
    const submitAction=async()=>{
      requests.length=0;
      d.querySelector('[data-act-save]').click();
      await new Promise(resolve=>setImmediate(resolve));
      const post=JSON.parse(requests.find(r=>r.url==='/api/settings/action').options.body);
      assert.equal(post.action,"live2d_action_save");
      return post.params;
    };
    const confirmDiscard=w.confirm;
    w.confirm=()=>false;
    d.querySelector('[data-binding-group="状态"]').click();
    assert.equal(selected(),"voice_wake");
    w.confirm=confirmDiscard;
    const added=await submitAction();
    assert.equal(added.id,"");
    assert.equal(added.hook,"jump");
    assert.equal(added.bundle.motion,"voice_wake");
    assert.equal(added.hold_ms,3400);
    showBindings([{...added,id:"a12345",summary:"侧耳倾听"}]);
    d.querySelector('[data-binding-group="自定义动作"]').click();
    d.querySelector('[data-action-new]').click();
    assert(d.querySelector('[data-act="hook"] option[value="jump"]').disabled);
    d.querySelector('[data-action-edit="a12345"]').click();
    assert.equal(selected(),"voice_wake");
    d.querySelector('[data-act="hook"]').value="";
    const manual=await submitAction();
    assert.equal(manual.id,"a12345");
    assert.equal(manual.hook,"");
    assert.equal(manual.bundle.motion,"voice_wake");
    assert.equal(manual.hold_ms,3400);
    assert.deepEqual(issues, []);
    console.log('dashboard DOM: script order, overview, scroll and keyboard controls OK');
  } finally {
    dom.window.close();
  }
})().catch(e => {console.error(e);process.exitCode=1;});
