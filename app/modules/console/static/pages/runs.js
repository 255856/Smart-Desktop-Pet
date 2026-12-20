"use strict";
/* ------------------------------------------------------------------
 * 会话概览默认读取四项，同时支持完整概览。
 * ------------------------------------------------------------------ */
/* 金额：**币种跟着后端走**（本项目是人民币 ¥）。
   以前这里写死 "$"，面板显示的是美元，实际账单是人民币 —— 差 7 倍。 */
function costSymbol(c){
  const c2=c||{};
  if(c2.symbol) return c2.symbol;
  return c2.currency==="USD"?"$":"¥";
}
function costAmount(c){
  const c2=c||{};
  const v=(c2.amount!=null?c2.amount:c2.value);
  return Number(v||0).toFixed(6);
}
function costMoney(c){ return costSymbol(c)+costAmount(c); }
function costCell(c){
  const c2=c||{};
  return costMoney(c2)+(c2.estimated!==false?'<span class="est-tag">估算</span>':"");
}
function fmtCardValue(c){
  const label=(c&&c.label)||"", value=c&&c.value;
  if(label.indexOf("成功率")>=0 || label.indexOf("命中率")>=0) return String(value);
  if(label.indexOf("耗时")>=0) return fmtDur(value);
  if(label.indexOf("花费")>=0) return costCell(c);
  if(typeof value==="number") return fmtNum(value);
  return esc(value);
}
function renderCards(ov){
  if(!ov || !ov.cards) return;
  const cls=["violet","green","blue","amber","violet","blue","amber","green"];
  const ico=["chat","check","wrench","zap","clock","layers","dollar","gauge"];
  $("#stats").innerHTML = ov.cards.map(function(c,i){
    return '<div class="stat '+cls[i%cls.length]+'"><div class="bar"></div>'
    + '<div class="ico">'+icon(ico[i%ico.length])+'</div>'
    + '<div class="num">'+fmtCardValue(c)+'</div>'
    + '<div class="label">'+esc(c.label)+'</div>'
    + '</div>';
  }).join("");
}

/* ------------------------------------------------------------------
 * 会话列表读取摘要，点开后才读取回复和事件。
 * ------------------------------------------------------------------ */
function renderRunList(){
  const box=$("#runList");
  let list=state.runs;
  if(state.filter!=="all") list=list.filter(r=>{
    const status=runStatus(r);
    return state.filter==="success"?["success","chat"].includes(status):state.filter==="failed"?["failed","failure","partial","provider_error"].includes(status):status===state.filter;
  });
  if(state.kw) list=list.filter(r=>(r.goal||"").toLowerCase().includes(state.kw));
  // 刷新别抢滚动位置：先记住当前位置，条目集合没变才写回去。
  // 显式读+写是为了跨浏览器确定性 —— Chrome 的 scroll anchoring 会顺手把位置
  // 保住，Safari 没有这套行为，不能赌浏览器兜底。
  const keepTop=box.scrollTop;
  const pager=$("#runPager");
  if(!list.length){
    box.innerHTML='<div class="empty" style="min-height:200px;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:10px;">'
      + icon("search",42)+'<div>没有符合条件的会话</div>'
      + ((state.filter!=="all"||state.kw)
          ? '<button type="button" class="btn" onclick="clearRunFilter()">清除筛选</button>' : "")
      + '</div>';
    box.dataset.listSig="";
    if(pager)pager.innerHTML="";
    return;
  }
  const SIZE=12;
  const page=paged(list,"runs",SIZE);
  // 条目集合变了才回到顶部：集合用「当前页可见条目」的 id 拼签名来判
  // （翻页 / 换筛选都会变；定时刷新不变，位置才留得住）。带上页码，
  // 防 id 重复或以后排序变更时签名撞车。
  // 边角：换筛选后可见条目完全一样时（比如 all 换到 success 而前 12 条恰好
  // 都是成功的），签名不变 → 保留滚动位置不回顶部；内容没变，这是合理的。
  const signatureKey=pgState.runs+"|"+page.map(r=>r.id).join(",");
  const keepScroll=box.dataset.listSig===signatureKey;
  box.dataset.listSig=signatureKey;
  box.innerHTML=page.map(function(r){
    const tags=[];
    if(r.mode==="mobile") tags.push('<span class="mini-tag">手机</span>');
    if(r.tool_calls>0) tags.push('<span class="mini-tag">'+icon("wrench",12)+' '+r.tool_calls+'</span>');
    if(r.total_steps>0) tags.push('<span class="mini-tag">'+icon("zap",12)+' '+r.total_steps+'</span>');
    return '<div class="run-item '+(r.id===state.selectedId?"active":"")+'" data-id="'+r.id+'">'
      + '<div class="goal">'+esc(r.goal||"(无内容)")+'</div>'
      + '<div class="meta">'+badge(runStatus(r))+'<span class="t">'+timeAgo(r.started_at)+'</span>'+tags.join("")+'</div>'
      + '</div>';
  }).join("");
  box.scrollTop=keepScroll?keepTop:0;
  if(pager)pager.innerHTML=pagerBar(list.length,"runs",SIZE);
}

function pickStreamText(events){
  let acc="";
  for(const e of events){
    if(e.kind==="text" && e.payload && e.payload.accumulated!=null)
      acc=e.payload.accumulated;
  }
  return acc;
}

/* JSON 语法高亮：先转义再上色，安全且零依赖 */
function jsonHighlight(value){
  let json;
  try{json=JSON.stringify(value,null,2);}catch(_){return esc(String(value));}
  return esc(json).replace(
    /("(\\u[a-f0-9]{4}|\\[^u]|[^\\"])*"(\s*:)?|\b(true|false)\b|\bnull\b|-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)/g,
    function(m){
      let cls="json-num";
      if(m.charAt(0)==='"')cls=/:$/.test(m)?"json-key":"json-str";
      else if(m==="true"||m==="false")cls="json-bool";
      else if(m==="null")cls="json-null";
      return '<span class="'+cls+'">'+m+'</span>';
    });
}
function rawKindClass(k){
  const map={error:"rk-err",tool:"rk-tool",plan:"rk-plan",text:"rk-text",
    finish:"rk-fin",reflection:"rk-refl",meta:"rk-meta",usage:"rk-usage"};
  return map[k]||"rk-other";
}

function toolPhase(name){
  const n=String(name||"");
  const exact={"desktop_control":"桌面操作","mcp_voice_sing":"合成语音","mcp_voice_speak":"合成语音",
    "mcp_voice_status":"查看音色",
    "mcp_aw_aw_get_recent_activities":"看看你在忙什么",
    "mcp_fs_read_file":"读取文件"};
  if(exact[n]) return exact[n];
  const groups=[
    [["recall_memory","asks_memory"],"读取记忆"],
    [["remember_fact","forget_memory","update_self","submit_slang","query_slang"],"写入记忆"],
    [["read_file","read_text_file","glob_files","grep_files","list_files"],"读取文件"],
    [["create_file","write_file","edit_file","multi_edit","delete_file"],"写入文件"],
    [["web_search","fetch_url_text","search_files"],"查找资料"],
    [["take_screenshot_tool","understand_image","ocr_image"],"读取屏幕"],
    [["open_app","open_website","open_terminal","open_file_explorer","open_notepad"],"打开应用"],
    [["add_reminder","delete_reminder","list_reminders","countdown","cancel_countdown"],"设置提醒"],
    [["system_info","get_current_time","date_info","get_battery","get_volume","get_brightness"],"读取状态"],
    [["play_animation","feed_self","change_pet_emotion","say_to_user","clear_bubble"],"做出反应"],
    [["calculate","convert_units"],"算数"]];
  for(const g of groups){ if(g[0].indexOf(n)>=0) return g[1]; }
  return "执行中";
}

function renderToolCard(p,mobile=false){
  const name=p.name||p.tool_name||"?";
  const cn=TOOL_NAME[name]||name;
  if(mobile){
    const labels={ok:"已完成",error:"执行失败",denied:"未获许可",rejected:"已拒绝",blocked:"已拦截"};
    const result=labels[p.status]||STATUS_CN[p.status]||"结果待核对";
    return '<div class="tl-card tool"><div class="cap">'+icon("wrench")+' '+esc(cn)
      +'<span class="mini-tag">'+esc(result)+'</span></div></div>';
  }
  const args=p.args||p.arguments||{};
  let kvHtml="";
  try{
    const keys=Object.keys(args);
    if(keys.length){
      kvHtml='<div class="kv">'+keys.map(function(k){
        return '<span class="pair"><span class="k">'+esc(k)+'</span><span class="v">'+esc(typeof args[k]==="object"?JSON.stringify(args[k]):args[k])+'</span></span>';
      }).join("")+'</div>';
    }
  }catch(_){}
  let result=p.result;
  if(result!=null && typeof result==="object") result=JSON.stringify(result,null,2);
  let resultHtml="";
  if(result!=null && result!==""){
    const rid="res"+Math.random().toString(36).slice(2,8);
    resultHtml='<div class="result-box" id="'+rid+'">'+esc(String(result))+'</div>'
      + '<button class="expand-btn" onclick="toggleResult(&#39;'+rid+'&#39;,this)">展开结果 ▾</button>';
  }
  return '<div class="tl-card tool">'
    + '<div class="cap">'+icon("wrench")+' '+esc(cn)+'<span class="mini-tag">'+esc(name)+'</span>'+'<span class="mini-tag" style="margin-left:6px;">'+esc(toolPhase(name))+'</span></div>'
    + kvHtml+resultHtml
    + '</div>';
}

function renderPlanCard(p){
  const steps=p.steps||[];
  return '<div class="tl-card">'
    + '<div class="cap" style="color:var(--blue);">'+icon("compass")+' 执行计划</div>'
    + '<ol style="margin:4px 0 0;padding-left:20px;">'
    + steps.map(function(s){
        return '<li style="margin-bottom:6px;font-size:12.5px;line-height:1.6;">'
        + '<div>'+esc(s.thought||"")+'</div>'
        + (s.tool_name?'<span class="mini-tag" style="margin-top:3px;">'+icon("wrench",12)+' '+esc(TOOL_NAME[s.tool_name]||s.tool_name)+'</span>':"")
        + '</li>';
      }).join("")
    + '</ol></div>';
}

function renderDetail(r){
  const panel=$("#detailPanel");
  const sameRun = panel.getAttribute("data-run-id")===String(r.id);
  const openRaw = {};
  if(sameRun){
    $$("#detailPanel details").forEach(function(d){
      if(d.open) openRaw[d.getAttribute("data-raw")||""]=true;
    });
  }
  const ev=r.events||[];
  const errEv=ev.find(e=>e.kind==="error");
  const st=runStatus(r);
  const isFail=(st==="failed"||st==="interrupted") || !!errEv;
  const answer=(r.final_answer||"").replace(/^\[错误\]\s*/,"");
  const errMsg=errEv ? (errEv.payload&&errEv.payload.message || JSON.stringify(errEv.payload)) : "";
  const a=answer.trim(), m=errMsg.trim();
  const answerDupError=!!m && !!a && (a===m || a.includes(m) || m.includes(a));
  const dur=r.finished_at? r.finished_at-r.started_at:null;
  const fallback=runLive(r)?"正在回复…":"暂无回复";
  panel.setAttribute("data-run-id", String(r.id));
  panel.innerHTML='<div class="detail">'
    + '<div class="run-reading-head">'+badge(st)+'<span>'+(r.mode==="mobile"?"手机 · ":"")+fmtTime(r.started_at)
    + (dur==null?"":" · "+fmtDur(dur))+'</span></div>'
    + '<h2 class="run-reading-title">'+esc(r.goal||"(无内容)")+'</h2>'
    + (isFail&&errMsg?'<div class="section-title">'+icon("xcircle")+' 错误信息</div>'
        + '<div class="error-banner"><span>'+icon("alert")+'</span><div>'+esc(errMsg)+'</div></div>':"")
    + (answerDupError
        ? '<div class="hint">'+icon("alert")+' 本次生成在出错前未产生有效回答，原因见上方错误信息。</div>'
        : '<div class="answer '+((st==="failed"||st==="interrupted")?"error":"")+'">'+(miniMd(answer)||fallback)+'</div>')
    + (r.meta?.restored ? '<p class="hint">从手机任务补录，旧记录没有保存工具详情。</p>' :
      '<details class="surface-details run-technical" data-raw="execution"><summary>执行详情 · '+Number(r.tool_calls||0)+' 次工具调用</summary></details>')
    + '</div>';
  // 事件中的原始 JSON 可能远大于回复本身，只在用户展开后排版。
  const execution=panel.querySelector(".run-technical");
  if(!execution)return;
  execution.ontoggle=()=>{
    if(!execution.open||!execution.isConnected||execution.childElementCount>1)return;
    renderExecution(execution,r,answer,openRaw);
  };
  if(openRaw.execution)execution.open=true;
}

function renderExecution(execution,r,answer,openRaw){
  const ev=r.events||[];
  const model=r.meta&&r.meta.model;

  const tl=ev.filter(e=>["plan","tool","reflection","meta"].includes(e.kind));
  let tlHtml;
  if(tl.length){
    tlHtml='<div class="timeline">'+tl.map(function(e,i){
      const p=e.payload||{};
      const live=(runLive(r)&&i===tl.length-1)?" live":"";
      if(e.kind==="tool")
        return '<div class="tl-item tool'+live+'"><div class="node">'+icon("wrench")+'</div>'+renderToolCard(p,r.mode==="mobile")+'</div>';
      if(e.kind==="plan")
        return '<div class="tl-item plan'+live+'"><div class="node">'+icon("compass")+'</div>'+renderPlanCard(p)+'</div>';
      if(e.kind==="reflection")
        return '<div class="tl-item reflection'+live+'"><div class="node">'+icon("eye")+'</div>'
          + '<div class="tl-card"><div class="cap" style="color:var(--accent-d);">'+icon("eye")+' 反思评估</div>'
          + '<div style="font-size:12.5px;">'+esc(p.comment||"")+' '
          + (p.verdict?'<span class="mini-tag" style="margin-left:6px;">'+esc(p.verdict)+'</span>':"")+'</div></div></div>';
      if(e.kind==="meta"){
        const label=p.event==="force_retry"?"自动重试":p.event||"内部事件";
        const note=p.reason||p.intent||"";
        return '<div class="tl-item meta'+live+'"><div class="node">'+icon("info")+'</div>'
          + '<div class="tl-card"><div class="cap" style="color:var(--sub);">'+icon("info")+' '+esc(label)+'</div>'
          + '<div style="font-size:12.5px;color:var(--sub);">'+esc(note)+'</div></div></div>';
      }
      return "";
    }).join("")+'</div>';
  } else {
    tlHtml='<div class="hint">'+icon("chat")+' 这是一条普通对话，没有调用工具或额外步骤。</div>';
  }

  const stream=pickStreamText(ev);
  const streamHtml = stream && stream!==answer
    ? '<details class="raw" data-raw="stream"><summary>查看生成过程（流式文本）</summary><pre>'+esc(stream)+'</pre></details>' : "";
  const rawHtml='<details class="raw" data-raw="events"><summary>原始事件（'+ev.length+' 条 · 开发者）</summary>'
    + ev.map(function(e){
        return '<div class="raw-event"><div class="raw-event-head">'
          + '<span class="raw-event-seq">#'+esc(e.seq)+'</span>'
          + '<span class="raw-kind '+rawKindClass(e.kind)+'">'+esc(e.kind)+'</span></div>'
          + '<pre>'+jsonHighlight(e.payload)+'</pre></div>';
      }).join("")+'</details>';

  const finish=ev.find(e=>e.kind==="finish");
  const emo=finish&&finish.payload&&finish.payload.emotion;

  execution.insertAdjacentHTML("beforeend",
      '<div class="d-meta"><span class="meta-cell">模式 <b>'+(MODE_CN[r.mode]||esc(r.mode))+'</b></span>'
    + '<span class="meta-cell">'+Number(r.total_steps||0)+' 步</span>'
    + (model?'<span class="meta-cell">模型 <b>'+esc(model)+'</b></span>':"")
    + (emo?'<span class="meta-cell">情绪 <b>'+esc(emo)+'</b></span>':"")+'</div>'
    + tlHtml+'<div id="runCompanionBlock"></div>'+streamHtml+rawHtml
    + (r.events_next_offset!=null?'<button class="btn" id="moreRunEvents">加载更多事件</button>':''));
  const feedback=execution.querySelector("#runCompanionBlock");
  loadCompanionCache().then(data=>{
    if(feedback.isConnected)feedback.innerHTML=renderCompanionForRun(r,data);
  });
  const moreEvents=execution.querySelector("#moreRunEvents");
  if(moreEvents) moreEvents.onclick=async function(){
    moreEvents.disabled=true;
    try{
      const next=await api("/api/runs/"+encodeURIComponent(r.id)+"?event_offset="+r.events_next_offset);
      if(state.selectedId===r.id&&moreEvents.isConnected){
        state.detail={...next,events:[...r.events,...next.events]};
        renderDetail(state.detail);
      }
    }catch(e){moreEvents.disabled=false;moreEvents.textContent="加载失败，点击重试";}
  };
  execution.querySelectorAll("details[data-raw]").forEach(d=>{
    if(openRaw[d.dataset.raw])d.open=true;
  });
}

let detailRequest=0;
async function selectRun(id,background=false){
  const revision=++detailRequest;
  if(!background){
    state.selectedId=id;
    state.detail=null;
    renderRunList();
    $("#detailPanel").innerHTML='<div class="detail">'+skeletonBlock(9)+'</div>';
  }
  try{
    const r=await api("/api/runs/"+encodeURIComponent(id));
    if(detailRequest===revision){ state.detail=r; renderDetail(r); }
  }catch(e){
    if(detailRequest!==revision||background)return;
    $("#detailPanel").innerHTML='<div class="empty"><div class="big">'+icon("alert",40)+'</div><div>加载失败：'+esc(e.message)+'</div></div>';
  }
}
