"use strict";
/* ------------------------------------------------------------------
 * 各 Tab 的加载器
 * ------------------------------------------------------------------ */
const TAB_LOADERS = {
  async cost(){
    const cfg=COST_RANGES[costRange]||COST_RANGES["24h"];
    const res=await Promise.all([
      api("/api/tokens/summary"),
      api("/api/tokens/series?bucket_ms="+cfg.ms),
      api("/api/tokens/turns?limit=200"),
    ]);
    state.cost=res;
    renderCost(res[0],res[1],res[2]);
  },
  async today(){ await loadToday(); },
  async inbox(){ await loadInbox(); },
  async memory(){
    const data=await api("/api/memory");
    state.memory=data;
    const select=document.getElementById("memoryCategory"), selected=select.value;
    select.innerHTML='<option value="">全部类别</option>'+Array.from(new Set((data.items||[]).map(m=>m.category||m.kind||"未分类"))).sort().map(c=>'<option>'+esc(c)+'</option>').join("");
    select.value=selected;
    renderMemory(data);
    MemNet.setData(data);
    if(state.tab==="memory"&&memMode==="net"&&!document.hidden)MemNet.start();
    await loadSleep();
    /* 记忆分区单独取：它不在 sidecar 里，取不到也不能拖垮整个 Tab */
    try{ renderMemPartitions(await api("/api/memory/partitions")); }
    catch(_){ renderMemPartitions(null); }
  },
  async decision(){
    state.companion = await api("/api/companion?decision_limit=200&outcome_limit=200");
    renderDecision(state.companion);
  },
  async tools(){
    const res=await Promise.all([api("/api/tools"),api("/api/reconciliation")]);
    state.tools=res;
    renderTools(res[0],res[1]);
  },
  async config(){
    const cfg=await api("/api/config");
    renderConfig(cfg);
    renderConfigEdit(cfg.edit);
    await loadSettings();
  },
  async settings(){
    await loadSettings();
    await loadToday();
  },
  async state(){
    renderState(await api("/api/state"));
  },
  async voice(){
    const v=await api("/api/voice");
    state.voice=v;
    renderVoice(v);
    await loadSettings();
    await loadVoiceJobs();
    await loadVoiceProfiles();
  },
  async health(){
    const h=await api("/api/health");
    state.health=h;
    renderHealth(h);
    try{
      const st=await api("/api/maintenance/status");
      const last=(st.last_results||[]).slice(-1)[0];
      if(last){
        $("#maintResult").innerHTML='<div class="hint">'+icon("info")+' 最近一次危险操作：'+esc(last.op||"")
          +' · '+esc(new Date((last.at||0)*1000).toLocaleString())
          + backupLine(last)+'</div>';
      }
    }catch(_){}
  },
  async runs(){ await refresh(); },
};

async function loadDiagnostics(){
  const retry=$("#diagnosticsRetry"), box=$("#startupDiagnostics");
  retry.disabled=true;
  try{
    const data=await api("/api/diagnostics");
    const issues=(data.items||[]).filter(x=>["degraded","unavailable"].includes(x.state));
    const summary=document.getElementById("diagnosticSummary");
    summary.textContent=issues.length?issues.length+" 项服务需关注":"服务可用";
    summary.dataset.warning=String(issues.length>0);
    document.getElementById("serviceNoticeText").textContent=issues.map(x=>x.name+"："+x.reason).join("；");
    document.getElementById("serviceNotice").hidden=!issues.length||sessionStorage.getItem("pet-dismissed-diagnostics")===JSON.stringify(issues);
    document.getElementById("dismissServiceNotice").onclick=()=>{document.getElementById("serviceNotice").hidden=true;sessionStorage.setItem("pet-dismissed-diagnostics",JSON.stringify(issues));};
    const labels={ready:"可用",configured:"已配置",degraded:"降级",unavailable:"不可用",disabled:"已关闭"};
    box.innerHTML=(data.items||[]).map(x=>'<section class="service-card"><div class="surface-head"><h2>'+esc(x.name)+'</h2><span class="today-pill '+(["ready","configured"].includes(x.state)?"ok":["degraded","unavailable"].includes(x.state)?"warn":"")+'">'+esc(labels[x.state]||x.state)+'</span></div>'
      +'<p>'+esc(x.reason)+'</p><button type="button" class="btn ghost" data-diagnostic-tab="'+esc(["朗读","唱歌"].includes(x.name)?"voice":x.tab)+'">查看'+(x.tab==="health"?"检查详情":"设置")+' '+icon("arrow-right")+'</button></section>').join("");
    box.querySelectorAll("[data-diagnostic-tab]").forEach(button=>button.onclick=()=>{
      const tab=document.querySelector('.tab[data-view="'+button.dataset.diagnosticTab+'"]');
      if(tab)tab.click();
      if(button.dataset.diagnosticTab==="health"){
        const detail=$("#view-health > .surface-details");detail.open=true;detail.scrollIntoView({behavior:"smooth",block:"start"});
      }
    });
  }catch(e){box.textContent="检查失败："+e.message;document.getElementById("diagnosticSummary").textContent="诊断不可用";}
  finally{retry.disabled=false;}
}

async function loadTab(name){
  const loader=TAB_LOADERS[name];
  if(!loader) return;
  try{
    await loader();
  }catch(e){
    const box=$("#view-"+name);
    if(box){
      const err=document.createElement("div");
      err.className="hint warn";
      err.style.margin="12px 0";
      err.innerHTML='加载失败：'+esc(e.message)
        +' <button type="button" class="btn" onclick="retryTab(&#39;'+name+'&#39;)">重试</button>';
      box.prepend(err);
    }
  }
}
function retryTab(name){
  const box=$("#view-"+name);
  if(box){
    $$("#view-"+name+" .hint.warn").forEach(function(h){h.remove();});
  }
  loadTab(name);
}

/* 分页 key → 重渲染函数（全部基于已缓存数据，不重新请求） */
const PG_RENDER={
  runs:()=>renderRunList(),
  decision:()=>{if(state.companion)renderDecision(state.companion);},
  outcome:()=>{if(state.companion)renderDecision(state.companion);},
  memGrid:()=>{if(state.memory)renderMemory(state.memory);},
  toolTable:()=>{if(state.tools)renderTools(state.tools[0],state.tools[1]);},
  toolCatalog:()=>{if(state.tools)renderToolCatalog(state.tools[0]);},
  costTurns:()=>{if(state.cost)renderCost(state.cost[0],state.cost[1],state.cost[2]);},
  healthFiles:()=>{if(state.health)renderHealth(state.health);},
  voiceModels:()=>{if(state.voice)renderVoice(state.voice);},
  voiceJobs:()=>renderVoiceJobs(),
};

/* ------------------------------------------------------------------
 * 刷新循环
 * ------------------------------------------------------------------ */
let refreshPending=null;
async function refresh(){
  if(refreshPending)return refreshPending;
  const tab=state.tab;
  refreshPending=(async()=>{
    try{
      const jobs=[api("/api/overview").then(renderCards)];
      if(tab==="runs")jobs.push((async()=>{
        const [stats,runs]=await Promise.all([api("/api/stats"),api("/api/runs?limit=100")]);
        state.stats=stats;state.runs=runs;
        if(state.tab!=="runs")return;
        renderRunList();
        const cur=state.runs.find(r=>r.id===state.selectedId);
        if(cur&&runLive(cur))await selectRun(state.selectedId);
        else if(state.detail)renderDetail(state.detail);
      })());
      if(tab==="today")jobs.push(loadToday());
      if(tab==="voice")jobs.push(loadVoiceJobs());
      await Promise.all(jobs);
      $("#liveBox").classList.remove("off");
      $("#liveText").textContent="更新于 "+new Date().toLocaleTimeString();
    }catch(e){
      $("#liveBox").classList.add("off");
      $("#liveText").textContent="连接失败";
    }
  })();
  try{await refreshPending;}finally{refreshPending=null;}
  // 切页发生在请求途中时，补一次当前页所需的数据。
  if(tab!==state.tab)return refresh();
}

async function refreshCompanion(){
  await loadCompanionCache();
  if(state.detail) renderDetail(state.detail);
}

const PAGES={
 today:["日常","今日","不着急。先看看桌宠，再开始今天的事。"],
 settings:["日常","桌宠","外观、互动和日常行为，按你的习惯来。"],
 inbox:["日常","收件箱","错过的提醒、任务结果与系统消息，都在这里。"],
 memory:["日常","记忆","在网络图中探索关联，或搜索你们记住的点滴。"],
 voice:["日常","声音","先听一小句，再选定她的声音。"],
 cost:["日常","用量与花费","这里的金额来自调用记录，计价口径会单独注明。"],
 runs:["高级","会话记录","先看回复与结果，需要时再展开执行详情。"],
 tools:["高级","工具与权限","能力解锁与权限授权分别管理。"],
 decision:["高级","行为记录","用易懂的记录，解释她为什么这样做。"],
 state:["高级","状态与成长","体力、心情、好感与成长进度。"],
 config:["高级","连接与偏好","模型连接、界面和通知偏好，各有自己的位置。"],
 health:["高级","诊断与维护","检查结果与维护操作，放在一起。"]
};
function navigatePage(name,updateHash=true){
 if(!PAGES[name])name="today";
 const changed=state.tab!==name;
 $$(".tab").forEach(t=>{const on=t.dataset.view===name;t.classList.toggle("active",on);if(on&&t.closest("details"))t.closest("details").open=true;});
 $$(".view").forEach(v=>v.classList.toggle("active",v.id==="view-"+name));
 state.tab=name; document.body.dataset.view=name;
 const p=PAGES[name];$("#crumbGroup").textContent=p[0]==="日常"?"我的桌宠":p[0];$("#crumbPage").textContent=p[1];$("#pageTitle").textContent=PAGE_TITLES[name]||p[1];document.title=p[1]+" · 陪伴手账";$("#pageDesc").textContent=p[2];
 $(".eyebrow").textContent="陪伴日常 / "+$("#pageTitle").textContent;
 if(name==="memory"&&memMode==="net"&&!document.hidden)MemNet.start();else MemNet.stop();
 vmSyncIndicator($("#view-"+name));
 if(updateHash&&location.hash!=="#"+name)history.replaceState(null,"","#"+name);
 if(changed)window.scrollTo(0,0);
 loadTab(name);
}
$$(".tab").forEach(t=>t.onclick=()=>navigatePage(t.dataset.view));
document.addEventListener("click",e=>{const b=e.target.closest("[data-go]");if(b)navigatePage(b.dataset.go);});
window.addEventListener("hashchange",()=>navigatePage(location.hash.slice(1),false));
$("#memorySearch").oninput=()=>{delete pgState.memGrid;if(state.memory)renderMemory(state.memory);};
$("#memoryCategory").onchange=()=>{delete pgState.memGrid;if(state.memory)renderMemory(state.memory);};
$("#runList").addEventListener("click",function(e){
  const item=e.target.closest(".run-item");
  if(item) selectRun(item.dataset.id);
});
// 筛选 chip 的选中态统一在这里同步：.active 与 aria-pressed 一起改，
// 两处调用点各写一份的话，迟早会漏掉一处，读屏软件就会念错状态。
function syncFilterChips(){
  $$("#filters .chip").forEach(function(x){
    const on=x.dataset.f===state.filter;
    x.classList.toggle("active",on);
    x.setAttribute("aria-pressed",String(on));
  });
}
function clearRunFilter(){
  state.filter="all"; state.kw="";
  const s=$("#search"); if(s)s.value="";
  syncFilterChips();
  delete pgState.runs; renderRunList();
}
document.addEventListener("keydown",function(e){
  const rv=document.getElementById("view-runs");
  if(!rv || !rv.classList.contains("active"))return;
  const ae=document.activeElement;
  const inList = ae===document.getElementById("runList") || (ae && ae.closest && ae.closest("#runList"));
  const onBody = ae===document.body || ae===document.documentElement;
  if(!inList && !onBody)return;
  const tag=(e.target&&e.target.tagName)||"";
  const typing=tag==="INPUT"||tag==="TEXTAREA"||tag==="SELECT"||(e.target&&e.target.isContentEditable);
  if(e.key==="Escape"){
    const s=$("#search");
    if(s && s.value){ s.value=""; state.kw=""; delete pgState.runs; renderRunList(); s.focus(); e.preventDefault(); }
    return;
  }
  if(typing)return;
  if(e.key==="ArrowDown"||e.key==="ArrowUp"){
    e.preventDefault();
    const items=$$("#runList .run-item");
    if(!items.length)return;
    let idx=items.findIndex(function(x){return x.dataset.id===String(state.selectedId);});
    if(idx<0)idx=(e.key==="ArrowDown"?-1:0);
    idx+=(e.key==="ArrowDown"?1:-1);
    if(idx<0)idx=0;
    if(idx>=items.length)idx=items.length-1;
    selectRun(items[idx].dataset.id);
  }else if(e.key==="Enter" && state.selectedId){
    selectRun(state.selectedId);
  }
});
$("#filters").addEventListener("click",function(e){
  const c=e.target.closest(".chip"); if(!c)return;
  state.filter=c.dataset.f; syncFilterChips();
  delete pgState.runs; renderRunList();
});
$("#search").addEventListener("input",function(e){state.kw=e.target.value.trim().toLowerCase();delete pgState.runs;renderRunList();});
$("#liveBox").onclick=function(){
  state.auto=!state.auto;
  $("#liveBox").classList.toggle("off",!state.auto);
  $(".dot",$("#liveBox")).classList.toggle("pulse",state.auto);
  $("#liveText").textContent=state.auto?("自动刷新中"):"已暂停";
};
$("#maintSwitch").addEventListener("change",function(e){
  state.maintOn=!!e.target.checked;
  $$(".maintenance-controls .danger-btn").forEach(function(b){b.disabled=!state.maintOn;});
});

/* 密钥「小眼睛」：默认藏着，点了才显示原值 */
document.addEventListener("click",function(e){
  const btn=e.target.closest?e.target.closest("[data-secret-eye]"):null;
  if(!btn)return;
  e.preventDefault();
  toggleSecretEye(btn);
});

/* 设置 Tab：保存 / 重读 / 恢复默认 / 滑块实时数值 */
$("#settingsSave").addEventListener("click",()=>saveSettings("pet"));
$("#settingsReload").addEventListener("click",function(){if(Object.keys(SETTINGS.draft).length&&!confirm("放弃尚未保存的修改并重新读取？"))return;SETTINGS.draft={};loadSettings();});
$("#settingsReset").addEventListener("click",function(){
  if(!window.confirm("把所有设置恢复成默认？\n\n（模型配置不动 —— 那是特意填的）"))return;
  settingsAction("reset_defaults");
});
document.addEventListener("input",function(e){
  const el=e.target;
  if(!el||!el.dataset||!el.dataset.set)return;
  if(el.type==="range"){
    const n=document.getElementById(el.id+"_n");
    if(n)n.textContent=el.value;
  }
});
document.addEventListener("click",function(e){
  const el=e.target.closest?e.target.closest(
    "[data-l2d],[data-l2d-reset],[data-avatar],[data-model],"+
    "[data-scene-edit],[data-scene-reset],[data-action-play],[data-action-edit],"+
    "[data-action-del],[data-action-new],[data-tg-item],[data-bd-preview],"+
    "[data-bd-save],[data-bd-cancel],[data-act-save],[data-act-cancel],"+
    "[data-model-action-play]"):null;
  if(!el)return;
  const d=el.dataset;
  if(d.modelActionPlay){ settingsAction("live2d_model_action_play",{key:d.modelActionPlay}); return; }
  if(d.l2dReset){ settingsAction("live2d_reset"); return; }
  if(d.l2d){ settingsAction("live2d_activate",{group_id:d.l2d,item_id:d.l2dItem}); return; }
  if(d.avatar){ settingsAction("set_avatar",{path:d.avatar}); return; }
  if(d.model){
    if(!window.confirm("换到模型「"+d.model+"」？\n\n要重启桌宠才生效，"+
      "每个模型各存一份场景配置。"))return;
    settingsAction("live2d_switch_model",{path:d.model});
    return;
  }
  if(d.sceneEdit){ SETTINGS.editing="scene:"+d.sceneEdit; renderL2dScenes(); return; }
  if(d.sceneReset){ settingsAction("live2d_scene_reset",{scene_id:d.sceneReset}); return; }
  if(d.actionPlay){ settingsAction("live2d_action_play",{id:d.actionPlay}); return; }
  if(d.actionEdit){ SETTINGS.editing="action:"+d.actionEdit; renderL2dActions(); return; }
  if(d.actionDel){
    if(!window.confirm("删掉这个自定义动作？"))return;
    settingsAction("live2d_action_delete",{id:d.actionDel});
    return;
  }
  if(d.actionNew){ SETTINGS.editing="action:new"; renderL2dActions(); return; }
  if(d.tgItem){
    el.classList.toggle("on");
    return;
  }
  if(d.bdPreview){
    settingsAction("live2d_preview",{bundle:_bundleOf(d.bdPreview)});
    return;
  }
  if(d.bdSave){
    const key=d.bdSave;
    if(key.indexOf("scene:")===0){
      settingsAction("live2d_scene_save",{
        scene_id:key.slice(6), bundle:_bundleOf(key)});
    }else{
      const id=key.slice(6);
      const act=(SETTINGS.appearance.actions||[]).filter(function(a){return a.id===id;})[0];
      const nameEl=document.querySelector('[data-act="name"]');
      const hookEl=document.querySelector('[data-act="hook"]');
      settingsAction("live2d_action_save",{
        id:id==="new"?"":id,
        name:nameEl?nameEl.value:(act?act.name:""),
        hook:hookEl?hookEl.value:"",
        bundle:_bundleOf(key),
        hold_ms:(_bundleOf(key).hold_ms||1600)});
    }
    return;
  }
  if(d.bdCancel||d.actCancel){ SETTINGS.editing=""; renderL2dScenes(); renderL2dActions(); return; }
  if(d.actSave){
    const key=d.actSave;
    const id=key.slice(6);
    const nameEl=document.querySelector('[data-act="name"]');
    const hookEl=document.querySelector('[data-act="hook"]');
    const bundle=_bundleOf(key);
    settingsAction("live2d_action_save",{
      id:id==="new"?"":id,
      name:nameEl?nameEl.value:"",
      hook:hookEl?hookEl.value:"",
      bundle:bundle,
      hold_ms:(bundle.hold_ms||1600)});
    return;
  }
});

/* 记忆：神经网络 / 列表 切换 */
$$("#memMode .vm-btn").forEach(function(b){
  b.addEventListener("click",function(){
    if(b.classList.contains("active"))return;
    $$("#memMode .vm-btn").forEach(function(x){x.classList.remove("active");});
    b.classList.add("active");
    memMode=b.dataset.mode;
    document.querySelector("[data-memory-switch]").innerHTML=(memMode==="net"?"查看全部记忆":"回到网络图")+' '+icon("arrow-right");
    $$("#memMode .vm-btn").forEach(x=>x.setAttribute("aria-selected",String(x===b)));
    if(memMode==="net"&&state.tab==="memory"&&!document.hidden){ MemNet.start(); }
    else{ MemNet.stop(); $("#memNodeDetail").style.display="none"; }
  });
});

/* 顶部分栏切换（统一）：vmGo + 全局点击 */
function vmGo(viewId,pane){
  const view=document.getElementById("view-"+viewId);
  if(!view)return;
  const bar=view.querySelector(".view-mode");
  if(bar)$$(".vm-btn",bar).forEach(function(b){b.classList.toggle("active",b.dataset.pane===pane);});
  $$(".vm-pane",view).forEach(function(p){p.classList.toggle("active",p.dataset.pane===pane);});
}
document.addEventListener("click",function(e){
  const b=e.target.closest(".vm-btn");
  if(!b)return;
  const bar=b.closest(".view-mode");
  if(!bar)return;
  const view=bar.closest(".view");
  if(!view)return;
  const pane=b.dataset.pane;
  if(!pane)return;
  $$(".vm-btn",bar).forEach(function(x){x.classList.toggle("active",x===b);});
  $$(".vm-pane",view).forEach(function(p){p.classList.toggle("active",p.dataset.pane===pane);});
  vmSyncIndicator(view);
});
document.addEventListener("click",function(e){
  const b=e.target.closest(".cost-btn");
  if(!b)return;
  const panel=b.closest(".panel");
  if(!panel)return;
  if(b.dataset.range){
    costRange=b.dataset.range;
    $$(".cost-btn[data-range]",panel).forEach(function(x){x.classList.toggle("active",x===b);});
    loadCostSeries();
    return;
  }
  const p=b.dataset.cost;
  costMetric=p;
  $$(".cost-btn[data-cost]",panel).forEach(function(x){x.classList.toggle("active",x===b);});
  if(state.cost)renderCostChart(state.cost[1],(state.cost[0]&&state.cost[0].cost&&state.cost[0].cost.currency)||"CNY");
});
function vmSyncIndicator(view){
  if(!view)return;
  requestAnimationFrame(function(){
    const bar=view.querySelector(".view-mode");
    if(!bar)return;
    const ind=bar.querySelector(".vm-indicator");
    const act=bar.querySelector(".vm-btn.active");
    if(!ind||!act)return;
    ind.style.left=act.offsetLeft+"px";
    ind.style.width=act.offsetWidth+"px";
  });
}
window.addEventListener("resize",function(){
  const av=document.querySelector(".view.active");
  if(av)vmSyncIndicator(av);
});

/* 记忆：睡觉（定时 + 立刻睡） */
$("#memSleepSave").addEventListener("click",async function(){
  const btn=this;
  btn.disabled=true;
  try{
    await apiRaw("/api/memory/sleep/schedule",{method:"POST",
      headers:{"content-type":"application/json"},
      body:JSON.stringify({enabled:$("#memSleepOn").checked,time:$("#memSleepAt").value})});
    await loadSleep("定时已保存。");
  }catch(e){
    $("#memSleepOut").innerHTML='<div class="sl-line">'+icon("alert")+' 保存失败：'
      +esc(e.message)+'</div>';
  }finally{
    btn.disabled=false;
  }
});
$("#memSleepRun").addEventListener("click",async function(){
  const btn=this;
  btn.disabled=true;
  btn.textContent="睡梦中…";
  $("#memSleepOut").innerHTML='<div class="sl-line">'+icon("hourglass")
    +' 正在整理记忆，模型在写摘要…</div>';
  try{
    const r=await apiRaw("/api/memory/sleep/run",{method:"POST",
      headers:{"content-type":"application/json"},body:JSON.stringify({})});
    if(r&&r.ok){
      await loadSleep();
      $("#memSleepOut").insertAdjacentHTML("afterbegin",'<div class="sl-line">'+icon("check")
        +' 睡好了：合并 '+(r.merged||0)+' 组，模糊 '+(r.blurred||0)+' 条，忘掉 '
        +(r.forgotten||0)+' 条。</div>');
      const data=await api("/api/memory");
      state.memory=data;
      renderMemory(data);
      MemNet.setData(data);
    }else{
      $("#memSleepOut").innerHTML='<div class="sl-line">'+icon("alert")+' 没睡成：'
        +esc((r&&r.error)||"未知原因")+'</div>';
    }
  }catch(e){
    $("#memSleepOut").innerHTML='<div class="sl-line">'+icon("alert")+' 没睡成：'
      +esc(e.message)+'</div>';
  }finally{
    btn.disabled=false;
    btn.textContent="现在睡一觉";
  }
});

$$(".maintenance-controls .danger-btn").forEach(function(b){
  b.disabled=true;
  b.onclick=function(){runMaintenance(b.dataset.op,b.dataset.confirm,b.textContent.trim());};
});
// 填充静态 HTML 中的 data-icon 占位（统一从 ICONS 取 SVG）
$$("[data-icon]").forEach(function(el){
  const sz = el.dataset.size ? parseInt(el.dataset.size, 10) : 15;
  el.insertAdjacentHTML("afterbegin", icon(el.dataset.icon, sz));
});

initCompanion();
initWorkspaceSurfaces();
loadDiagnostics();
navigatePage(location.hash.slice(1)||"today",false);
refresh();
setInterval(function(){ if(state.auto&&!document.hidden) refresh(); },5000);
setInterval(function(){ if(state.auto&&!document.hidden&&["decision","state"].includes(state.tab)) refreshCompanion(); },15000);

// 初始化 3D 神经网络（WebGL 不可用则静默降级，不影响其它功能）
MemNet.init();
// 页面隐藏时暂停渲染，回到前台且在记忆视图 + net 模式时恢复
document.addEventListener("visibilitychange",function(){
  if(document.hidden)MemNet.stop();
  else if(state.tab==="memory"&&memMode==="net")MemNet.start();
});
