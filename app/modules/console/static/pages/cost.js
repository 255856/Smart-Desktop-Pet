"use strict";
/* ------------------------------------------------------------------
 * Tab 成本：/api/tokens/summary /api/tokens/series /api/tokens/turns
 * ------------------------------------------------------------------ */
let costMetric="spend";
let costRange="24h";
const COST_RANGES={"24h":{ms:3600000,n:24},"7d":{ms:21600000,n:28},"30d":{ms:86400000,n:30}};
const CC_PALETTE=["#a64d68","#608c81","#c59861","#9181ad","#bf7d6c","#708b9f","#b48c9e","#94a87a","#b5a181","#7b7d8e"];
function ccLabel(m){ return m==="requests"?"请求数":m==="spend"?"花费金额":"调用量"; }
function ccTimeLabel(ts,range){
  const d=new Date(ts*1000), p=function(n){return String(n).padStart(2,"0");};
  if(range==="24h") return p(d.getHours())+":"+p(d.getMinutes());
  if(range==="7d") return p(d.getMonth()+1)+"-"+p(d.getDate())+" "+p(d.getHours())+":00";
  return p(d.getMonth()+1)+"-"+p(d.getDate());
}
function renderCostChart(series, cur){
  const box=$("#costChart");
  if(!box)return;
  const items=(series&&series.items)||[];
  if(!items.length){ box.innerHTML='<div class="hint">还没有 token 账本数据。</div>'; return; }
  if(!state.costColors)state.costColors={};
  const colors=state.costColors;
  const range=COST_RANGES[costRange]||COST_RANGES["24h"];
  function val(mm){
    if(costMetric==="requests") return Number(mm.requests||0);
    if(costMetric==="spend") return Number((mm.cost&&mm.cost.amount)||0);
    return Number(mm.total_tokens||0);
  }
  function fmtSmart(v){
    v=Number(v||0);
    if(costMetric==="spend") return (cur==="USD"?"$":"¥")+v.toFixed(2);
    if(v<1000) return String(Math.round(v));
    if(v<1e6) return (v/1e3).toFixed(1)+"K";
    if(v<1e9) return (v/1e6).toFixed(2)+"M";
    return (v/1e9).toFixed(2)+"B";
  }
  // 把 API items 按 ts 建索引，再填充完整时间轴
  const itemMap={};
  items.forEach(function(it){ itemMap[it.ts]=it; });
  // 以最新 ts 为终点，往前推 n 个桶
  const latestTs=items[items.length-1].ts;
  const buckets=[];
  for(let i=range.n-1;i>=0;i--){
    const ts=latestTs - i*(range.ms/1000);
    const it=itemMap[ts]||{ts:ts,models:{}};
    let mm=it.models||{};
    if(!Object.keys(mm).length && (it.total_tokens||it.requests||(it.cost&&it.cost.amount))) mm={unknown:it};
    buckets.push({it:it,mm:mm});
  }
  // 收集所有模型名
  const models=[];
  buckets.forEach(function(b){
    Object.keys(b.mm).forEach(function(mn){ if(models.indexOf(mn)<0)models.push(mn); });
  });
  // 计算 max 和 total
  let rawMax=0, total=0;
  buckets.forEach(function(b){
    let tot=0; Object.keys(b.mm).forEach(function(k){tot+=val(b.mm[k]);});
    if(tot>rawMax)rawMax=tot; total+=tot;
  });
  // Y轴 nice number：算出漂亮的 step，4个间隔5个刻度
  function niceScale(v){
    if(v<=0) v=1;
    const rawStep=v/4;
    const exp=Math.floor(Math.log10(rawStep));
    const base=Math.pow(10,exp);
    const f=rawStep/base;
    let nice;
    if(f<=1) nice=1;
    else if(f<=2) nice=2;
    else if(f<=2.5) nice=2.5;
    else if(f<=5) nice=5;
    else nice=10;
    const step=nice*base;
    return {step:step, max:step*4};
  }
  const scale=niceScale(rawMax);
  const yMax=scale.max, yStep=scale.step;
  const avg=buckets.length?total/buckets.length:0;
  const headTitle=costRange==="24h"?"小时趋势":(costRange==="7d"?"近7天趋势":"每日趋势");
  const headSub=costMetric==="requests"?"按请求数堆叠":(costMetric==="spend"?"按花费堆叠":"按 token 堆叠");
  // 生成柱子
  const cols=buckets.map(function(b){
    const mm=b.mm, keys=Object.keys(mm);
    let tot=0; keys.forEach(function(k){tot+=val(mm[k]);});
    const h=tot>0?Math.max(Math.round(tot/yMax*100),1.5):0;
    const segs=keys.map(function(k){
      const v=val(mm[k]);
      if(v<=0)return "";
      if(!colors[k])colors[k]=CC_PALETTE[Object.keys(colors).length%CC_PALETTE.length];
      const f=Math.max(Math.round(v/tot*100),1);
      return '<div class="cc-seg" style="flex:'+f+';background:'+colors[k]+'"></div>';
    }).join("");
    const rows=keys.map(function(k){
      const v=val(mm[k]);
      if(!colors[k])colors[k]=CC_PALETTE[Object.keys(colors).length%CC_PALETTE.length];
      return '<div class="cc-tip-r"><i style="background:'+colors[k]+'"></i>'+esc(k)+'<b>'+fmtSmart(v)+'</b></div>';
    }).join("");
    if(h===0) return '<div class="cc-col" style="height:2%"></div>';
    return '<div class="cc-col" style="height:'+h+'%">'
      + '<div class="cc-tip"><div class="cc-tip-t">'+esc(ccTimeLabel(b.it.ts,costRange))+'</div>'+rows+'</div>'
      + segs+'</div>';
  }).join("");
  // X轴标签间隔：24h每2桶(2h)、7d每4桶(1d)、30d每5桶(5d)
  const xStep=costRange==="24h"?2:(costRange==="7d"?4:5);
  const xaxis=buckets.map(function(b,idx){
    return '<span class="cc-x">'+(idx%xStep===0?esc(ccTimeLabel(b.it.ts,costRange)):"")+'</span>';
  }).join("");
  const legend=models.map(function(mn){
    if(!colors[mn])colors[mn]=CC_PALETTE[Object.keys(colors).length%CC_PALETTE.length];
    return '<span class="cc-lg"><i style="background:'+colors[mn]+'"></i>'+esc(mn)+'</span>';
  }).join("");
  // Y轴刻度：4,3,2,1,0 * step
  const ticks=[4,3,2,1,0].map(function(i){
    return '<span style="bottom:'+(i/4*100)+'%">'+fmtSmart(yStep*i)+'</span>';
  }).join("");
  const grid=[4,3,2,1,0].map(function(i){
    return '<i style="bottom:'+(i/4*100)+'%"></i>';
  }).join("");
  box.innerHTML='<div class="cc-head"><div class="cc-head-l"><span class="cc-head-t">'+headTitle+'</span>'
    + '<span class="cc-head-s">'+headSub+'</span></div>'
    + '<div class="cc-head-r"><span><b>'+fmtSmart(total)+'</b> 总量</span><span class="div">|</span>'
    + '<span><b>'+fmtSmart(avg)+'</b> 平均/桶</span></div></div>'
    + '<div class="cc-legend">'+legend+'</div>'
    + '<div class="cc-chart">'
    + '<div class="cc-yaxis">'+ticks+'</div>'
    + '<div class="cc-body"><div class="cc-grid">'+grid+'</div><div class="cc-plot">'+cols+'</div></div>'
    + '</div>'
    + '<div class="cc-xaxis">'+xaxis+'</div>';
}
async function loadCostSeries(){
  const cfg=COST_RANGES[costRange]||COST_RANGES["24h"];
  try{
    const series=await api("/api/tokens/series?bucket_ms="+cfg.ms);
    if(state.cost)state.cost[1]=series;
    renderCostChart(series,(state.cost[0]&&state.cost[0].cost&&state.cost[0].cost.currency)||"CNY");
  }catch(e){
    const box=$("#costChart"); if(box)box.innerHTML='<div class="hint">加载失败：'+esc(e.message)+'</div>';
  }
}
function renderCost(summary, series, turns){
  const t=summary||{};
  function hrClass(rate){ rate=Number(rate||0); return rate>=0.6?"hi":(rate>=0.3?"mid":"lo"); }
  function tShort(ts){ if(!ts)return "—"; const d=new Date(ts*1000); const p=n=>String(n).padStart(2,"0"); return p(d.getMonth()+1)+"-"+p(d.getDate())+" "+p(d.getHours())+":"+p(d.getMinutes()); }
  const cost=t.cost||{};
  const cur=cost.currency||"CNY";
  const src=cost.price_source||"";
  const est=cost.estimated!==false;
  $("#costSource").textContent=shortPath(t.source);
  $("#costErr").innerHTML = t.error
    ? '<div class="hint amber" style="margin-top:12px;">'+icon("alert")+' '+esc(t.error)+'</div>' : "";
  $("#costPriceNote").innerHTML='<div class="hint" style="margin-top:10px;">'+icon("info")
    +' 价目表：<span class="name">'+esc(cost.price_table||"（未标注）")+'</span> · 币种 <b>'
    +esc(cur)+' '+esc(costSymbol(cost))+'</b>'
    +(src?' · 按模型 '+esc(src):'')
    +(est?' · <b>含估算</b>：部分模型使用备用费率':'')
    +'</div>';
  const hit=Number(t.cache_hit_tokens||0), miss=Number(t.cache_miss_tokens||0);
  $("#costKpis").innerHTML=[
    kpi("记录花费 · "+cur, costMoney(cost), est?"含估算金额":"按价目表计算"),
    kpi("模型请求", fmtNum(t.requests), fmtNum(t.sessions)+" 段会话 · "+fmtNum(t.total_tokens)+" tokens"),
    kpi("缓存命中", pct(t.cache_hit_rate), "命中 "+fmtNum(hit)+" / 未命中 "+fmtNum(miss)),
  ].join("");

  renderCostChart(series, cur);

  const brk=[];
  const bySession=t.by_session||{}, byModel=t.by_model||{}, byBackend=t.by_backend||{};
  [["会话",bySession],["模型",byModel],["后端",byBackend]].forEach(function(pair){
    const label=pair[0], table=pair[1]||{};
    const rows=Object.keys(table).map(function(k){return [k,table[k]];})
      .sort(function(a,b){return (b[1].total_tokens||0)-(a[1].total_tokens||0);});
    if(!rows.length) return;
    brk.push('<div class="sub-head" style="margin-top:14px;font-size:13px;">按'+label+'</div>'
      + '<div class="tbl-wrap"><table class="tbl cost-split"><colgroup>'
      + '<col style="width:20%"><col style="width:8%"><col style="width:14%">'
      + '<col style="width:12%"><col style="width:12%"><col style="width:12%"><col style="width:22%">'
      + '</colgroup><thead><tr><th>'+label+'</th><th class="num">请求</th>'
      + '<th class="num">token</th><th class="num">命中</th><th class="num">未命中</th><th class="num">命中率</th>'
      + '<th class="num">花费（'+esc(cur)+'）</th></tr></thead><tbody>'
      + rows.map(function(row){
          const k=row[0], v=row[1];
          return '<tr><td class="name">'+esc(k||"(无)")+'</td>'
            + '<td class="num">'+fmtNum(v.requests)+'</td><td class="num">'+fmtNum(v.total_tokens)+'</td>'
            + '<td class="num">'+fmtNum(v.cache_hit_tokens)+'</td><td class="num">'+fmtNum(v.cache_miss_tokens)+'</td>'
            + '<td class="num hitrate '+hrClass(v.cache_hit_rate)+'">'+pct(v.cache_hit_rate)+'</td>'
            + '<td class="num cost-money">'+costCell(v.cost)+'</td></tr>';
        }).join("")
      + '</tbody></table></div>');
  });
  $("#costBreak").innerHTML = brk.join("") || '<div class="hint">台账里还没有会话/模型拆分。</div>';

  const turnsItems=(turns&&turns.items)||[];
  const costTurnsPager=$("#costTurnsPager");
  if(!turnsItems.length){
    $("#costTurns").innerHTML='<tbody><tr><td style="color:var(--faint);">暂无逐请求明细</td></tr></tbody>';
    if(costTurnsPager)costTurnsPager.innerHTML="";
  }else{
    const rows=turnsItems.slice().sort(function(a,b){return (b.ts||0)-(a.ts||0);});
    const TURN_SIZE=5;
    $("#costTurns").innerHTML='<thead><tr><th>时间</th><th>会话 / 模型</th><th>用量</th><th>币种 / 花费</th><th>口径</th></tr></thead>'
      + '<tbody>'+paged(rows,"costTurns",TURN_SIZE).map(function(r){
          return '<tr>'
            + '<td class="num">'+esc(tShort(r.ts))+'</td>'
            + '<td class="name">'+esc(r.session_id||"未标注会话")+'<small>'+esc(r.model||"未标注模型")+' · '+esc(r.backend||"—")+' · #'+esc(r.request_index)+'</small></td>'
            + '<td>'+fmtNum(r.total_tokens)+' tokens<small>输入 '+fmtNum(r.prompt_tokens)+' · 输出 '+fmtNum(r.completion_tokens)+'<br>缓存命中 '+fmtNum(r.cache_hit_tokens)+' · 未命中 '+fmtNum(r.cache_miss_tokens)+' · 写入 '+fmtNum(r.cache_write_tokens)+'</small></td>'
            + '<td class="cost-money">'+esc((r.cost||{}).currency||cur)+' '+costCell(r.cost)+'</td>'
            + '<td>'+((r.cost||{}).estimated===false?"按价目表计算":"含估算")+'</td></tr>';
        }).join("")+'</tbody>';
    if(costTurnsPager)costTurnsPager.innerHTML=pagerBar(rows.length,"costTurns",TURN_SIZE,true);
  }
}
