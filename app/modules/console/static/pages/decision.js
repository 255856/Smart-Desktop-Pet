"use strict";
/* ------------------------------------------------------------------
 * Tab 决策：/api/companion
 * ------------------------------------------------------------------ */
function renderDecision(c){
  if(!c){ $("#decisionList").innerHTML='<div class="hint warn">决策日志读取失败。</div>'; return; }
  $("#decisionSource").textContent=shortPath(c.persist_path);
  const st=c.state||{};
  const q=st.quantize||{};
  $("#decisionKpis").innerHTML=[
    kpi("等级", "Lv."+(st.level||1), "EXP "+Number(st.exp||0).toFixed(1)),
    kpi("心情", Number(st.feeling||0).toFixed(1), q.mood||""),
    kpi("饱食", Number(st.strength_food||0).toFixed(1), q.satiety||""),
    kpi("好感", Number(st.likability||0).toFixed(1), q.favor||""),
    kpi("最近决策数", fmtNum((c.decisions||[]).length), "companion_log.txt"),
    kpi("最近结果数", fmtNum((c.outcomes||[]).length), "companion_log.txt"),
  ].join("");

  const decs=(c.decisions||[]).slice().sort((a,b)=>Number(b.ts||0)-Number(a.ts||0));
  $("#decisionCount").textContent=decs.length+" 条记录";
  $("#decisionList").innerHTML = decs.length ? paged(decs,"decision",5).map(function(d){
    const action=d.tool||d.action||"行为记录";
    return '<article class="behavior-item"><time>'+esc(fmtTime(d.ts))+'</time>'
      + '<h3>'+esc(TOOL_NAME[action]||action)+'</h3><p>'+esc(d.reason||"这条记录没有附加原因。")+'</p>'
      + '<span class="today-pill">'+esc(d.decision||d.result||"已记录")+'</span>'
      + (d.root_run_id ? '<p>请求 '+esc(d.root_run_id.slice(0,12))+' · 状态 v'+esc(d.state_version||0)
        +' · '+esc(d.rule_id||d.decision_source||'')+'</p>' : '')
      + (d.budget ? '<p>模型 '+esc(d.budget.requests)+'/'+esc(d.budget.max_requests)
        +' · 工具 '+esc(d.budget.tools)+'/'+esc(d.budget.max_tools)+'</p>' : '')
      + '<details><summary>查看原始记录</summary><pre>'+esc(JSON.stringify(d,null,2))+'</pre></details></article>';
  }).join("")+pagerBar(decs.length,"decision",5,true) : '<div class="hint">还没有决策记录。</div>';

  const outs=c.outcomes||[];
  $("#outcomeList").innerHTML = outs.length ? paged(outs,"outcome",15).map(function(o){
    return '<div class="trace-row outcome">'
      + '<div class="ts">'+esc(fmtTime(o.ts))+'</div>'
      + '<div class="body">'+esc(o.tool||"")+' · Δ心情 '+Number(o.feeling_delta||0).toFixed(1)
      + ' · Δ饱食 '+Number(o.food_delta||0).toFixed(1)
      + ' · Δ好感 '+Number(o.favor_delta||0).toFixed(1)
      + ' · ΔEXP '+Number(o.exp_delta||0).toFixed(1)+'</div>'
      + '<div class="arrow">Lv.'+esc(o.level_before)+'→'+esc(o.level_after)+'</div>'
      + '<div class="body">'+esc(o.reason||o.outcome||'')
      +' · 请求 '+esc((o.root_run_id||'').slice(0,12))
      +' · 状态 v'+esc((o.state_before||{}).version||0)+'→v'+esc((o.state_after||{}).version||0)+'</div></div>';
  }).join("")+pagerBar(outs.length,"outcome",15,true) : '<div class="hint">还没有结果记录。</div>';

  const cfg=c.config||{};
  $("#decisionConfig").innerHTML=Object.keys(cfg).map(function(k){
    const v=cfg[k];
    return '<div class="config-block"><b>'+esc(k)+'</b>：'+esc(typeof v==="object"?JSON.stringify(v):v)+'</div>';
  }).join("");
}
