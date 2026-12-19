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
    syncMemoryGraph();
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
    const inv=await api("/api/tools");
    const recon=inv.reconciliation??await api("/api/reconciliation");
    state.tools=[inv,recon];
    renderTools(inv,recon);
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
  toolTable:()=>{if(state.tools)renderToolStats(...state.tools);},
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
      const jobs=[];
      if(tab!=="today"&&tab!=="inbox")jobs.push(refreshUnread());
      if(tab==="runs")jobs.push((async()=>{
        const [summary,runs]=await Promise.all([api("/api/overview?runs_only=true"),api("/api/runs?limit=100&compact=true")]);
        if(state.tab!=="runs")return;
        state.stats=summary.stats;state.runs=runs;
        renderCards(summary);
        renderRunList();
        const cur=state.runs.find(r=>r.id===state.selectedId);
        // 列表先于详情结束时再取一次最终正文。已结束的对话保留选区和展开状态。
        if(cur && state.detail?.id===cur.id &&
           (runLive(cur)||runStatus(cur)!==runStatus(state.detail))){
          await selectRun(cur.id,true);
        }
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

let companionRefreshing=false;
async function refreshCompanion(){
  const tab=state.tab;
  if(companionRefreshing||!["decision","state"].includes(tab))return;
  if(tab==="decision"&&$("#view-decision details[open]"))return;
  companionRefreshing=true;
  try{
    const data=await api(tab==="state"?"/api/state":"/api/companion?decision_limit=200&outcome_limit=200");
    if(state.tab!==tab||document.hidden||!state.auto)return;
    if(tab==="state")renderState(data);
    else if(!$("#view-decision details[open]")){
      state.companion=data;
      renderDecision(data);
    }
  }catch(_){
    // 保留上一份可用记录。
  }finally{companionRefreshing=false;}
}

// 网络图第一次可见时才申请 WebGL。列表模式读取的新数据在切回时补上。
let graphInitialized=false, graphData=null;
function syncMemoryGraph(){
  if(state.tab!=="memory"||memMode!=="net"||document.hidden){
    MemNet.stop();
    return;
  }
  if(!graphInitialized){
    graphInitialized=true;
    MemNet.init();
  }
  if(!MemNet.isReady||!state.memory)return;
  if(graphData!==state.memory){
    MemNet.setData(state.memory);
    graphData=state.memory;
  }
  if(state.memory.items?.length)MemNet.start();
  else MemNet.stop();
}

// 在插入图标和未读数前记录导航名称，标题和侧栏共用同一份文案。
const PAGES=new Map($$(".tab").map(t=>[t.dataset.view,t.textContent.trim()]));
function navigatePage(name,updateHash=true){
 if(!PAGES.has(name))name="today";
 const changed=state.tab!==name;
 $$(".tab").forEach(t=>{
   const on=t.dataset.view===name;
   t.classList.toggle("active",on);
   if(on)t.setAttribute("aria-current","page");
   else t.removeAttribute("aria-current");
 });
 $$(".view").forEach(v=>v.classList.toggle("active",v.id==="view-"+name));
 state.tab=name; document.body.dataset.view=name;
 $("#pageTitle").textContent=PAGES.get(name);
 document.title=PAGES.get(name)+" · "+$(".brand-text").textContent;
 // 其他页没有定期获取桌宠快照，允许从顶栏直接重试连接。
 const chat=$('[data-companion="open_chat"]');
 if(name!=="today"&&!chat.hasAttribute("aria-busy"))chat.disabled=false;
 syncInboxTimer();
 $(".tab.active").scrollIntoView?.({inline:"nearest",block:"nearest"});
 syncMemoryGraph();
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
  syncInboxTimer();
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
$("#settingsReload").addEventListener("click",reloadPetSettings);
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
    "[data-model-action-play],[data-binding-group],[data-bind-hook]"):null;
  if(!el)return;
  const d=el.dataset;
  if(d.bindingGroup===SETTINGS.bindingGroup&&d.bindingGroup)return;
  const current=document.querySelector(".set-editor [data-bd-preview]")?.closest(".set-editor");
  if(current&&(d.bindingGroup||d.bindHook||d.sceneEdit||d.actionEdit||d.actionNew||d.sceneReset||d.actionDel||d.model)){
    const changed=[...current.querySelectorAll("input,select,[data-tg-item]")].some(field=>{
      if(field.matches("[data-tg-item]"))return field.classList.contains("on")!==field.hasAttribute("data-original-on");
      if(field.type==="radio")return field.checked!==field.defaultChecked;
      if(field.tagName==="SELECT")return field.selectedIndex!==Math.max(0,[...field.options].findIndex(o=>o.defaultSelected));
      return field.value!==field.defaultValue;
    });
    if(changed&&!window.confirm("当前动作还没有保存，放弃修改吗？"))return;
  }
  if(d.bindingGroup){
    SETTINGS.bindingGroup=d.bindingGroup;
    SETTINGS.editing="";
    renderL2dScenes();
    renderL2dActions();
    return;
  }
  if(d.bindHook){ SETTINGS.editing="hook:"+d.bindHook; renderL2dActions(); return; }
  if(d.modelActionPlay){ settingsAction("live2d_model_action_play",{key:d.modelActionPlay}); return; }
  if(d.l2dReset){ settingsAction("live2d_reset"); return; }
  if(d.l2d){ settingsAction("live2d_activate",{group_id:d.l2d,item_id:d.l2dItem}); return; }
  if(d.avatar){ settingsAction("set_avatar",{path:d.avatar}); return; }
  if(d.model){
    if(!window.confirm("立即切换到模型「"+d.model+"」？\n\n每个模型单独保存场景配置。"))return;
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
    settingsAction("live2d_preview",{bundle:_bundleOf(d.bdPreview),
      scene_id:d.bdPreview.startsWith("scene:")?d.bdPreview.slice(6):""});
    return;
  }
  if(d.bdSave){
    settingsAction("live2d_scene_save",{scene_id:d.bdSave.slice(6),bundle:_bundleOf(d.bdSave)});
    return;
  }
  if(d.bdCancel||d.actCancel){ SETTINGS.editing=""; renderL2dScenes(); renderL2dActions(); return; }
  if(d.actSave){
    const key=d.actSave;
    const id=key.slice("action:".length);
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
    syncMemoryGraph();
    if(memMode!=="net")$("#memNodeDetail").style.display="none";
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
  btn.textContent="整理中…";
  $("#memSleepOut").innerHTML='<div class="sl-line">'+icon("hourglass")
    +' 正在整理记忆，模型在写摘要…</div>';
  try{
    const r=await apiRaw("/api/memory/sleep/run",{method:"POST",
      headers:{"content-type":"application/json"},body:JSON.stringify({})});
    if(r&&r.ok){
      await loadSleep();
      $("#memSleepOut").insertAdjacentHTML("afterbegin",'<div class="sl-line">'+icon("check")
        +' 整理完成，合并 '+(r.merged||0)+' 组，模糊 '+(r.blurred||0)+' 条，忘掉 '
        +(r.forgotten||0)+' 条。</div>');
      const data=await api("/api/memory");
      state.memory=data;
      renderMemory(data);
      syncMemoryGraph();
    }else{
      $("#memSleepOut").innerHTML='<div class="sl-line">'+icon("alert")+' 整理失败：'
        +esc((r&&r.error)||"未知原因")+'</div>';
    }
  }catch(e){
    $("#memSleepOut").innerHTML='<div class="sl-line">'+icon("alert")+' 整理失败：'
      +esc(e.message)+'</div>';
  }finally{
    btn.disabled=false;
    btn.textContent="立即整理";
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
if(!["today","inbox","runs"].includes(state.tab))refreshUnread();
setInterval(function(){ if(state.auto&&!document.hidden) refresh(); },5000);
setInterval(function(){ if(state.auto&&!document.hidden&&["decision","state"].includes(state.tab)) refreshCompanion(); },15000);

document.addEventListener("visibilitychange",function(){
  syncMemoryGraph();
  syncInboxTimer();
  if(state.auto&&!document.hidden){
    if(state.tab==="inbox")pollInbox();
    else refresh();
  }
});
