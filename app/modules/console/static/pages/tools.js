"use strict";
/* ------------------------------------------------------------------
 * Tab 工具：/api/tools + /api/reconciliation
 * ------------------------------------------------------------------ */
function renderTools(inv, recon){
  renderToolCatalog(inv);
  $("#toolCount").textContent=((inv&&inv.count)||0)+" 个";
  $("#toolErr").innerHTML = (inv && inv.available===false)
    ? '<div class="hint warn" style="margin-top:12px;">'+icon("alert")+' 工具注册表读取失败：对账脚本不可用。</div>' : "";

  const details=$("#toolDetails");
  const display=()=>{if(details.open)renderToolStats(inv,recon);};
  details.ontoggle=display;
  display();
}

function renderToolStats(inv,recon){
  const tools=(inv&&inv.tools)||[];
  const servers=(inv&&inv.mcp_by_server)||{};
  const mcpNames=Object.keys(servers);
  $("#toolKpis").innerHTML=[
    kpi("工具总数", fmtNum((inv&&inv.count)||0),
        fmtNum((inv&&inv.builtin_count)||0)+" 内置 + "
        +fmtNum((inv&&inv.mcp_count)||0)+" MCP", "violet"),
    kpi("内置工具", fmtNum((inv&&inv.builtin_count)||0), "app/agents/tools/*.py"),
    kpi("MCP 工具", fmtNum((inv&&inv.mcp_count)||0),
        mcpNames.map(function(s){return s+" "+(servers[s]||[]).length;}).join(" · "), "blue"),
    kpi("已登记解锁表", fmtNum((inv&&inv.unlock_total)||0),
        "MCP 默认解锁等级 "+((inv&&inv.mcp_default_level)!=null?(inv.mcp_default_level):8)),
    kpi("调用过的工具", fmtNum(tools.filter(function(t){return t.calls>0;}).length), "来自 traces.db"),
    kpi("对账差异", fmtNum((recon&&recon.error_count)||0),
        (recon&&recon.available===false)?"对账不可用":"阻断类差异", "amber"),
  ].join("");

  const riskCount={};
  for(const t of tools){
    const k=t.risk_label||"UNKNOWN";
    riskCount[k]=(riskCount[k]||0)+1;
  }
  const rTotal=tools.length||1;
  $("#toolRisk").innerHTML = Object.keys(riskCount).length
    ? Object.keys(riskCount).sort().map(function(k){return barRow(esc(k),riskCount[k],rTotal);}).join("")
    : '<div class="hint">没有工具数据。</div>';

  const al=(inv&&inv.allowlist)||null;
  if(!al){
    $("#toolAllowlist").innerHTML='<div class="hint warn">'+icon("alert")
      +' 读不到执行期白名单（app/core/configuration/companion_config.yaml 的 tool_allowlist 段）。</div>';
  }else{
    const blocked=al.blocked||[], dead=al.dead_entries||[], deadP=al.dead_prefixes||[];
    let html='<div class="hint">'+(al.available
      ? ('来源：app/core/configuration/companion_config.yaml 的 tool_allowlist 段 · 精确名 '
         +fmtNum(al.exact_count)+' 个 · 前缀桶 '
         +((al.prefixes||[]).map(function(p){return esc(p);}).join("、")||"（无）"))
      : esc(al.note||"（白名单不可用）"))+'</div>';
    html+='<div class="grid3" style="margin-top:10px;">'
      +kpi("放行", fmtNum((al.allowed||[]).length), "执行期允许调用", "green")
      +kpi("拦截", fmtNum(blocked.length), "白名单没覆盖 → 执行期硬拒", blocked.length?"warn":"")
      +kpi("白名单死条目", fmtNum(dead.length+deadP.length), "登记了但注册表里没有", (dead.length||deadP.length)?"amber":"")
      +'</div>';
    if(blocked.length){
      html+='<div class="hint warn" style="margin-top:10px;">'+icon("alert")
        +' 这 '+blocked.length+' 个工具注册表里有、白名单没登记，执行期会被拒：'
        +'<span class="name">'+blocked.map(esc).join("、")+'</span></div>';
    }
    if(dead.length||deadP.length){
      html+='<div class="hint amber" style="margin-top:10px;">'+icon("info")
        +' 白名单里有、注册表里没有的死条目：<span class="name">'
        +dead.map(esc).join("、")
        +(deadP.length?("（前缀 "+deadP.map(esc).join("、")+"）"):"")
        +'</span></div>';
    }
    $("#toolAllowlist").innerHTML=html;
  }

  const toolTablePager=$("#toolTablePager");
  if(!tools.length){
    $("#toolTable").innerHTML='<tbody><tr><td style="color:var(--faint);">没有工具数据</td></tr></tbody>';
    if(toolTablePager)toolTablePager.innerHTML="";
  }else{
    const TOOL_SIZE=10;
    $("#toolTable").innerHTML='<thead><tr><th>工具</th><th>来源</th><th>MCP server</th><th>风险等级</th>'
      + '<th>解锁等级</th><th>白名单</th><th class="num">调用</th><th class="num">失败</th><th class="num">失败率</th></tr></thead>'
      + '<tbody>'+paged(tools,"toolTable",TOOL_SIZE).map(function(t){
          return '<tr>'
            + '<td class="name">'+esc(t.name)+'</td>'
            + '<td>'+(t.source==="mcp"?'<span class="mini-tag">MCP</span>':"内置")+'</td>'
            + '<td>'+esc(t.server||"—")+'</td>'
            + '<td>'+esc(t.risk_label||"—")+(t.risk_level!=null?' <span class="mini-tag">'+t.risk_level+'</span>':"")+'</td>'
            + '<td>'+(t.unlock_level==null?"—":esc(t.unlock_level))+'</td>'
            + '<td>'+(t.allowlisted==null?"—":t.allowlisted===false
                ? '<span class="mini-tag warn">拦截</span>'
                : '<span class="mini-tag ok">放行</span>')+'</td>'
            + '<td class="num">'+fmtNum(t.calls)+'</td>'
            + '<td class="num">'+fmtNum(t.failures)+'</td>'
            + '<td class="num">'+pct(t.failure_rate)+'</td></tr>';
        }).join("")+'</tbody>';
    if(toolTablePager)toolTablePager.innerHTML=pagerBar(tools.length,"toolTable",TOOL_SIZE,true);
  }

  if(!recon || recon.available===false){
    $("#reconBox").innerHTML='<div class="hint warn">'+icon("alert")+' 对账结果不可用：'+esc((recon&&recon.error)||"未知原因")+'</div>';
    return;
  }
  const srcs=recon.sources||{};
  let html='<div class="hint">对账脚本：scripts/check_tool_docs.py · 注册表 '+fmtNum(recon.live_count)+' 个 · 阻断类差异 '+fmtNum(recon.error_count)+' 条</div>';
  Object.keys(srcs).forEach(function(name){
    const src=srcs[name]||{};
    const onlySrc=src.only_in_source||[], onlyLive=src.only_in_live||[];
    html+='<div class="sub-head" style="margin-top:12px;font-size:13px;">'+esc(name)
      + ' <span class="mini-tag">共有 '+fmtNum(src.both)+'</span>'
      + ' <span class="mini-tag warn">文档多 '+onlySrc.length+'</span>'
      + ' <span class="mini-tag ok">注册表多 '+onlyLive.length+'</span></div>';
    if(!onlySrc.length && !onlyLive.length){
      html+='<div class="hint ok">'+icon("check")+' 两边一致。</div>';
    }else{
      html+='<div class="config-block"><b>只在文档里：</b>'+esc(onlySrc.join(", ")||"—")+'</div>'
        + '<div class="config-block"><b>只在注册表里：</b>'+esc(onlyLive.join(", ")||"—")+'</div>';
    }
  });
  const ph=(recon.phantoms)||[];
  if(ph.length){
    html+='<div class="sub-head" style="margin-top:12px;font-size:13px;">幽灵工具（被引用但注册表里没有）</div>'
      + ph.map(function(p){return '<div class="config-block"><b>'+esc(p.name)+'</b>：'+esc((p.refs||[]).join(", "))+'</div>';}).join("");
  }
  const errs=(recon.errors)||[];
  if(errs.length){
    html+='<div class="sub-head" style="margin-top:12px;font-size:13px;">阻断类差异</div>'
      + errs.map(function(e){return '<div class="error-banner"><span>'+icon("alert")+'</span><div>'+esc(typeof e==="string"?e:JSON.stringify(e))+'</div></div>';}).join("");
  }
  $("#reconBox").innerHTML=html;
}
