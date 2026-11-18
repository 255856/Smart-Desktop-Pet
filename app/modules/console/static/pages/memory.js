"use strict";
/* ------------------------------------------------------------------
 * Tab 记忆：/api/memory（sidecar 的 JSON 卡片）+ /api/memory/sleep
 * ------------------------------------------------------------------ */
/* 记忆 sidecar（独立进程：python -m memory_sidecar serve --port 8788）的状态行 */
function sidecarLine(sc){
  const ok=!!sc.reachable;
  const models=(sc&&sc.models)||{};
  const detail = ok
    ? ('在线 · '+(sc.cards==null?"?":sc.cards)+' 张卡 · 向量 '+esc(models.embed||"—")+' · 精排 '+esc(models.rerank||"—")
       +(sc.degraded?' · <b>已降级</b>：'+esc((sc.degradation||[]).join("；")):''))
    : ('没连上（'+esc(sc.error||"记忆服务没在跑")+'）—— 桌宠照常聊天，只是没有长期记忆');
  return '<div class="hint '+(ok?"ok":"warn")+'" style="margin-top:8px;">'
    + icon(ok?"check":"alert")+' 记忆 sidecar：<span class="name">'+esc(sc.url||"")+'</span> · '+detail+'</div>';
}

/* 记忆分区（身份 / 价值 / 程序性）—— 常量块：不在 sidecar 的记忆卡里，
   但每一轮都进 system prompt，主人得能在控制台看见它们现在是什么。 */
function renderMemPartitions(data){
  const box=$("#memPartitions");
  if(!box)return;
  const blocks=(data&&data.blocks)||[];
  if(!blocks.length){ box.innerHTML=""; box.style.display="none"; return; }
  box.style.display="";
  let h='<div class="mp-sub">'+icon("brain")+' 记忆分区（常量块）'
    +'<span class="mini-tag">每轮进 system prompt · 改文件即生效</span>'
    +'<span class="mp-hint">'+esc((data&&data.note)||"")+'</span></div>';
  h+='<div class="mp-grid">';
  blocks.forEach(function(b){
    h+='<div class="mp-card"><div class="mp-head"><span class="mp-title">'+esc(b.header||b.key||"")
      +'</span><span class="mp-path">'+esc(b.path||"")+'</span></div>';
    const items=b.items||[];
    if(!items.length){ h+='<div class="mp-empty">（空）</div>'; }
    items.forEach(function(it){
      const text=it.text||it.content||it.task||"";
      let extra="";
      if(b.key==="values"&&it.level){
        extra='<span class="mp-lv">'+esc(it.level_label||it.level)+"</span>";
      }
      if(b.key==="procedures"){
        if(it.steps&&it.steps.length) extra+='<span class="mp-lv">'+esc(it.steps.join(" → "))+"</span>";
        if(it.success_rate!=null) extra+='<span class="mp-rate">成功率 '+Math.round(Number(it.success_rate)*100)+"%</span>";
      }
      h+='<div class="mp-item">'+extra+'<span class="mp-text">'+esc(text)+"</span></div>";
    });
    h+="</div>";
  });
  h+="</div>";
  box.innerHTML=h;
}

function renderMemory(data){
  const allItems=(data&&data.items)||[];
  const kw=(document.getElementById("memorySearch").value||"").toLowerCase();
  const category=document.getElementById("memoryCategory").value;
  const items=allItems.filter(m=>(!kw||String(m.content||"").toLowerCase().includes(kw))&&(!category||(m.category||m.kind||"未分类")===category));
  const sc=(data&&data.sidecar)||{};
  const ok=!!(data&&data.ok);
  $("#memCount").textContent=(data&&data.count!=null?data.count:items.length)+" 条";
  $("#memorySummary").textContent=ok?"已经记住 "+fmtNum(data.count??allItems.length)+" 件小事":"记忆服务暂未连接";

  const byKind=(data&&data.by_kind)||{}, byImp=(data&&data.by_importance)||{};
  $("#memStoreHint").innerHTML = sidecarLine(sc)
    + '<div class="hint" style="margin-top:8px;">'+icon("info")+' '+esc((data&&data.note)||"")+'</div>';

  $("#memKpis").innerHTML=[
    kpi("活跃卡片", fmtNum(allItems.length), "JSON 卡片（唯一真值）", ok?"green":"warn"),
    kpi("被召回过的卡片", fmtNum((data&&data.access_hits)||0), "hitCount > 0", "green"),
    kpi("向量索引", fmtNum(((data&&data.stats||{}).vector||{}).count||0), "Chroma 行数（派生）"),
    kpi("BM25 文档", fmtNum(((data&&data.stats||{}).bm25||{}).docs||0), "关键词腿（派生）"),
  ].join("");

  const kTotal=Object.keys(byKind).reduce(function(a,k){return a+byKind[k];},0);
  const iTotal=Object.keys(byImp).reduce(function(a,k){return a+byImp[k];},0);
  let dist="";
  if(!kTotal && !iTotal){
    dist = ok ? '<div class="hint">卡片库里还没有记忆。</div>'
              : '<div class="hint warn">'+icon("alert")+' 记忆 sidecar 没连上，没有可展示的卡片。</div>';
  }else{
    dist = '<div class="sub-head" style="margin-top:6px;font-size:13px;">按 kind</div>'
      + Object.keys(byKind).map(function(k){return barRow(esc(k||"fact"),byKind[k],kTotal);}).join("")
      + '<div class="sub-head" style="margin-top:14px;font-size:13px;">按 importance</div>'
      + Object.keys(byImp).sort(function(a,b){return Number(b)-Number(a);})
          .map(function(k){return barRow("重要性 "+esc(k),byImp[k],iTotal);}).join("");
  }
  $("#memDist").innerHTML=dist;

  const memGridPager=$("#memGridPager");
  if(!items.length){
    $("#memGrid").innerHTML=emptyBox(allItems.length?"没有符合条件的记忆":ok?"还没有记住任何事":"记忆 sidecar 没在跑","brain");
    if(memGridPager)memGridPager.innerHTML="";
    return;
  }
  const MEM_SIZE=12;
  $("#memGrid").innerHTML=paged(items,"memGrid",MEM_SIZE).map(function(m){
    return '<details class="mem"><summary>'
      + '<span class="cat-tag">'+esc(memoryKindLabel(m.category||m.kind||"未分类"))+'</span>'
      + '<div class="content">'+esc(m.content)+'</div>'
      + '<time title="'+esc(fmtTime(m.created_at))+'">'+esc(timeAgo(m.created_at))+'</time></summary><div class="foot">'
      + '<span>重要性 '+Number(m.importance||0).toFixed(2)+'</span>'
      + '<span class="mini-tag '+(Number(m.hit_count||0)>0?"ok":"")+'">命中 '+(m.hit_count||0)+'</span>'
      + '</div><pre>'+esc(JSON.stringify(m,null,2))+'</pre></details>';
  }).join("");
  if(memGridPager)memGridPager.innerHTML=pagerBar(items.length,"memGrid",MEM_SIZE,true);
}

/* 睡觉：定时设置 + 这一觉的计划 + 上次的结果 */
function renderSleep(d){
  const st=(d&&d.state)||{};
  const plan=(d&&d.plan)||{};
  const counts=plan.counts||{};
  const tag=$("#memSleepTag");
  tag.textContent=st.enabled?("每天 "+st.time):"没开定时";
  tag.className="mini-tag"+(st.enabled?"":" warn");
  const on=$("#memSleepOn");
  if(on)on.checked=!!st.enabled;
  const at=$("#memSleepAt");
  if(at&&st.time)at.value=st.time;

  const out=[];
  if(plan.ok===false){
    out.push('<div class="sl-line">'+icon("alert")+' '
      +esc(plan.reason||"记忆 sidecar 没连上，算不出这一觉的计划。")+'</div>');
  }else{
    out.push('<div class="sl-line">'+icon("info")+' 这一觉会：合并 <b>'+(counts.clusters||0)
      +'</b> 组相似记忆，模糊 <b>'+(counts.blur||0)+'</b> 条，忘掉 <b>'+(counts.forget||0)+'</b> 条。</div>');
  }
  const last=st.lastReport||{};
  if(last.at){
    out.push('<div class="sl-line">'+icon("check")+' 上次睡觉（'+fmtTime(last.at/1000)
      +'）：合并 '+(last.merged||0)+' 组，模糊 '+(last.blurred||0)+' 条，忘掉 '
      +(last.forgotten||0)+' 条。</div>');
    (last.summaries||[]).forEach(function(s){
      out.push('<div class="sl-line sl-sum">· '+esc(s)+'</div>');
    });
  }
  $("#memSleepOut").innerHTML=out.join("");
}
async function loadSleep(note){
  let d=null;
  try{ d=await api("/api/memory/sleep"); }
  catch(e){ d={ok:false,plan:{ok:false,reason:e.message}}; }
  renderSleep(d);
  if(note){
    $("#memSleepOut").insertAdjacentHTML("afterbegin",
      '<div class="sl-line">'+icon("check")+' '+esc(note)+'</div>');
  }
}
