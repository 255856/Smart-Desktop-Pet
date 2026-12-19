"use strict";
/* ------------------------------------------------------------------
 * Tab 配置：/api/config（API key 只显示 configured / length / valid）
 * ------------------------------------------------------------------ */
function renderConfig(cfg){
  if(!cfg){ $("#configModel").innerHTML='<div class="hint warn">配置读取失败。</div>'; return; }
  $("#modelConnectionState").textContent=cfg.model&&cfg.base_url?"已配置 · 待调用验证":"尚未配置完整";
  $("#configPath").textContent=shortPath(cfg.config_path);
  $("#configErr").innerHTML = cfg.error
    ? '<div class="hint amber" style="margin-bottom:10px;">'+icon("alert")+' '+esc(cfg.error)+'</div>' : "";
  $("#configModel").innerHTML=
      '<div class="config-block"><b>模型</b>：'+esc(cfg.model||"—")+'</div>'
    + '<div class="config-block"><b>base_url</b>：'+esc(cfg.base_url||"—")+'</div>'
    + '<div class="config-block"><b>backend</b>：'+esc("LangChain")+'</div>'
    + '<div class="config-block"><b>temperature</b>：'+esc(cfg.temperature==null?"—":cfg.temperature)
    + ' · <b>max_tokens</b>：'+esc(cfg.max_tokens==null?"—":cfg.max_tokens)
    + ' · <b>stream</b>：'+esc(cfg.stream==null?"—":cfg.stream)
    + ' · <b>timeout</b>：'+esc(cfg.timeout==null?"—":cfg.timeout)+'</div>';

  const k=cfg.api_key||{};
  $("#configKey").innerHTML=
      '<div class="config-block"><b>已配置</b>：'+(k.configured?"是":"否")+'</div>'
    + '<div class="config-block"><b>长度</b>：'+esc(k.length||0)+' 字符</div>'
    + '<div class="config-block"><b>看起来是有效 key</b>：'+(k.valid?"是":"否")+'</div>'
    + '<div class="hint ok" style="margin-top:8px;">'+icon("shield")+' 面板永远不返回 key 内容，只报「配没配 / 多长 / 是不是占位符」。</div>';

  const unlock=cfg.unlock||{};
  const levels=unlock.levels||{};
  const keys=Object.keys(levels);
  $("#configUnlock").innerHTML = keys.length
    ? keys.map(function(lv){
        return '<div class="sub-head" style="margin-top:8px;font-size:13px;">等级 '+esc(lv)
          + ' <span class="mini-tag">'+((levels[lv]||[]).length)+' 个</span></div>'
          + '<div class="config-block">'+esc((levels[lv]||[]).join(", "))+'</div>';
      }).join("")
    : '<div class="hint">没有解锁表。</div>';
}

/* ------------------------------------------------------------------
 * 配置编辑：把 config.yaml 的可改段暴露到控制台（PUT /api/config）
 * ------------------------------------------------------------------ */
function renderConfigEdit(e){
  const box=$("#configEdit");
  if(!box)return;
  if(!e){ box.innerHTML='<div class="hint warn">配置读取失败。</div>'; return; }
  function field(id,label,type,val,opts,secret){
    if(type==="bool") return '<label class="cfg-row"><span>'+esc(label)+'</span><span class="switch"><input type="checkbox" id="'+id+'"'+(val?" checked":"")+'></span></label>';
    if(type==="select") return '<label class="cfg-row"><span>'+esc(label)+'</span><select id="'+id+'">'+opts.map(function(o){return '<option value="'+esc(o)+'"'+(String(val)===String(o)?" selected":"")+'>'+esc(o)+'</option>';}).join("")+'</select></label>';
    if(type==="secret") return '<label class="cfg-row"><span>'+esc(label)+'</span>'
      +secretFieldHtml({id:id,configured:!!val,placeholder:"留空 = 不改",source:"config",
        section:(secret||{}).section,field:(secret||{}).field})+'</label>';
    if(type==="number") return '<label class="cfg-row"><span>'+esc(label)+'</span><input type="number" id="'+id+'" value="'+esc(val)+'" min="0" step="1"></label>';
    return '<label class="cfg-row"><span>'+esc(label)+'</span><input type="text" id="'+id+'" value="'+esc(val)+'"></label>';
  }
  const tk=(e.brain&&e.brain.tavily_key)||{};
  const mm=e.multimodal||{},mk=mm.api_key||{};
  const keySources={multimodal:"独立多模态密钥",environment:"环境变量",llm:"共享聊天密钥",none:"未配置"};
  const rows=[
    '<div class="sub-head">提醒</div>'+field("cfg_reminder_enabled","提醒开关","bool",!!(e.reminder&&e.reminder.enabled)),
    '<div class="sub-head">应用</div>'
      +field("cfg_app_open_chat_on_start","启动时打开对话","bool",!!(e.app&&e.app.open_chat_on_start))
      +field("cfg_app_start_minimized","启动最小化","bool",!!(e.app&&e.app.start_minimized))
      +field("cfg_app_log_level","日志级别","select",(e.app&&e.app.log_level)||"INFO",["INFO","DEBUG","WARNING","ERROR"]),
    '<div class="sub-head">多模态与桌面识图</div>'
      +field("cfg_mm_enabled","启用多模态","bool",!!mm.enabled)
      +field("cfg_mm_desktop_vision","用聊天模型识别窗口","bool",!!mm.desktop_vision_use_chat)
      +'<div class="hint" style="grid-column:1/-1;">开启后，桌面识图优先使用当前聊天模型。每张窗口图片都需单独确认。关闭后恢复专用识图配置，未配置时只用本机识别。</div>'
      +'<div class="sub-head">媒体生成 · 远程 API</div>'
      +field("cfg_mm_provider","接口协议","select",mm.provider||"auto",["auto","minimax","openai"])
      +field("cfg_mm_base_url","API 地址（留空共享聊天配置）","text",mm.base_url||"")
      +field("cfg_mm_api_key","多模态 API Key","secret",mk.configured,null,{section:"multimodal",field:"api_key"})
      +'<div class="hint" style="grid-column:1/-1;">仅调用远程 API，无需 ComfyUI 或本地生成模型。协议 auto 按域名识别。当前密钥：'+esc(keySources[mm.api_key_source]||"未配置")+(mk.configured?"（已配置）":"")+'；留空保留。MiniMax 订阅 Key 与多模态权限请按套餐核对。</div>'
      +'<div class="hint" style="grid-column:1/-1;">当前 API 地址：'+esc(mm.effective_base_url||"未配置")+' · 此处配置保存后，下次生成生效。</div>'
      +field("cfg_mm_image_model","图像模型（如 image-01）","text",mm.image_model||"")
      +field("cfg_mm_aspect_ratio","图片宽高比","select",mm.aspect_ratio||"1:1",["1:1","16:9","4:3","3:2","2:3","3:4","9:16","21:9"])
      +field("cfg_mm_video_model","视频模型（如 MiniMax-H3）","text",mm.video_model||"")
      +field("cfg_mm_video_resolution","视频分辨率","select",mm.video_resolution||"768P",["480P","768P","2K"])
      +field("cfg_mm_video_timeout","视频等待上限（秒）","number",mm.video_timeout_s||600)
      +field("cfg_mm_video_base_url","视频 API 地址（可选）","text",mm.video_base_url||"")
      +field("cfg_mm_audio_model","音频模型（speech-2.8-hd／music-3.0）","text",mm.audio_model||"")
      +field("cfg_mm_audio_voice","语音音色 ID","text",mm.audio_voice_id||"female-yujie"),
    '<div class="sub-head">智能中枢</div>'
      +field("cfg_brain_tools_enabled","允许工具调用","bool",!!(e.brain&&e.brain.tools_enabled))
      +field("cfg_brain_tavily","Tavily API Key","secret",(tk.configured?"已配置":""),null,{section:"brain",field:"tavily_key"})
      +'<div class="hint" style="grid-column:1/-1;">当前：'+(tk.configured?("已配置（"+esc(tk.length||0)+" 字符）"):"未配置")+' · 留空 = 不改</div>',
    '<div class="sub-head">语音输入（ASR）</div>'
      +field("cfg_asr_enabled","启用 ASR","bool",!!(e.asr&&e.asr.enabled))
      +field("cfg_asr_model_size","模型大小","select",(e.asr&&e.asr.model_size)||"base",["tiny","base","small","medium","large-v3"])
      +field("cfg_asr_language","语言","text",(e.asr&&e.asr.language)||"zh"),
    '<div class="sub-head">MCP</div>'
      +field("cfg_mcp_enabled","启用 MCP","bool",!!(e.mcp&&e.mcp.enabled))
      +field("cfg_mcp_timeout","调用超时（秒）","number",(e.mcp&&e.mcp.call_timeout)!=null?e.mcp.call_timeout:30),
    '<div class="sub-head">对话</div>'
      +field("cfg_chat_show_tools","显示工具步骤","bool",!!(e.chat&&e.chat.show_tool_steps))
      +field("cfg_chat_timeout","请求超时（秒）","number",(e.chat&&e.chat.request_timeout_s)!=null?e.chat.request_timeout_s:20),
    '<div class="sub-head">窗口</div>'
      +field("cfg_win_taskbar","显示在任务栏","bool",!!(e.window&&e.window.show_in_taskbar)),
    '<div class="sub-head">桌宠渲染</div>'
      +field("cfg_pet_live2d_dir","Live2D 模型目录","text",(e.pet_live2d&&e.pet_live2d.model_dir)||""),
  ];
  box.innerHTML='<div class="cfg-grid">'+rows.join("")+'</div>'
    +'<div style="margin-top:14px;display:flex;gap:12px;align-items:center;">'
    +'<button type="button" class="btn" id="cfgSaveBtn">保存配置</button>'
    +'<span id="cfgSaveMsg" class="hint"></span></div>';
  const btn=$("#cfgSaveBtn");
  if(btn) btn.onclick=function(){ saveConfigEdit(); };
}

async function saveConfigEdit(){
  const msg=$("#cfgSaveMsg");
  if(msg){ msg.textContent="保存中…"; msg.className="hint"; }
  function gv(id){const el=$("#"+id);if(!el)return "";const value=el.value.trim();return el.dataset.secret&&value===el.dataset.secretOriginal?"":value;}
  function gb(id){const el=$("#"+id);return !!el&&el.checked;}
  const payload={
    reminder:{enabled:gb("cfg_reminder_enabled")},
    app:{open_chat_on_start:gb("cfg_app_open_chat_on_start"),
         start_minimized:gb("cfg_app_start_minimized"),
         log_level:gv("cfg_app_log_level")},
    multimodal:{enabled:gb("cfg_mm_enabled"),desktop_vision_use_chat:gb("cfg_mm_desktop_vision"),provider:gv("cfg_mm_provider"),
                base_url:gv("cfg_mm_base_url"),api_key:gv("cfg_mm_api_key"),
                image_model:gv("cfg_mm_image_model"),aspect_ratio:gv("cfg_mm_aspect_ratio"),
                video_model:gv("cfg_mm_video_model"),video_resolution:gv("cfg_mm_video_resolution"),
                video_timeout_s:parseInt(gv("cfg_mm_video_timeout")||"600",10),
                video_base_url:gv("cfg_mm_video_base_url"),audio_model:gv("cfg_mm_audio_model"),
                audio_voice_id:gv("cfg_mm_audio_voice")},
    brain:{tools_enabled:gb("cfg_brain_tools_enabled"),
           tavily_key:gv("cfg_brain_tavily")},
    asr:{enabled:gb("cfg_asr_enabled"),model_size:gv("cfg_asr_model_size"),language:gv("cfg_asr_language")},
    mcp:{enabled:gb("cfg_mcp_enabled"),call_timeout:parseInt(gv("cfg_mcp_timeout")||"0",10)},
    chat:{show_tool_steps:gb("cfg_chat_show_tools"),request_timeout_s:parseInt(gv("cfg_chat_timeout")||"0",10)},
    window:{show_in_taskbar:gb("cfg_win_taskbar")},
    pet_live2d:{model_dir:gv("cfg_pet_live2d_dir")},
  };
  try{
    const res=await apiRaw("/api/config",{method:"PUT",headers:{"Content-Type":"application/json"},body:JSON.stringify(payload)});
    if(res&&res.config){renderConfig(res.config);renderConfigEdit(res.config.edit);}
    const current=$("#cfgSaveMsg");
    if(current){
      current.textContent=(res.applied&&res.applied.length ? "已写入："+res.applied.join("、") : "没有写入变更")
        +(res.rejected&&res.rejected.length ? "；未接受："+res.rejected.join("、") : "")
        +(res.error ? "；失败原因："+res.error : "")
        +(res.restart&&res.restart.length ? "；重启后生效" : "");
      if(res.recovery){
        const undo=document.createElement("button");undo.className="btn";undo.textContent="恢复本次修改前的配置";
        undo.onclick=async()=>{
          undo.disabled=true;
          try{
            const restored=await apiRaw("/api/config/restore",{method:"POST",headers:{"Content-Type":"application/json"},
              body:JSON.stringify({recovery:res.recovery,revision:res.revision})});
            if(!restored.ok)throw new Error(restored.error);
            renderConfig(restored.config);renderConfigEdit(restored.config.edit);
            $("#cfgSaveMsg").textContent="已恢复，重启后生效。";
          }catch(e){current.textContent="恢复失败："+e.message;}
        };current.appendChild(undo);
      }
    }
  }catch(e){
    if(msg){ msg.textContent="保存失败："+e.message; msg.className="hint amber"; }
  }
}

/* ------------------------------------------------------------------
 * Tab 状态：/api/state
 * ------------------------------------------------------------------ */
function renderState(st){
  if(!st){ $("#stateBars").innerHTML='<div class="hint warn">状态读取失败。</div>'; return; }
  $("#statePath").textContent=shortPath(st.path);
  $("#stateErr").innerHTML = st.error
    ? '<div class="hint amber" style="margin-bottom:10px;">'+icon("alert")+' '+esc(st.error)+'</div>'
    : (!st.exists ? '<div class="hint amber" style="margin-bottom:10px;">'+icon("alert")+' 还没有 pet_state.json（主程序可能没在跑）。</div>' : "");
  if(!st.exists){
    $("#stateLevel").textContent="尚未生成";
    $("#stateBars").innerHTML='<div class="inbox-empty">桌宠运行后，会在这里留下成长记录。</div>';
    $("#stateUnlock").innerHTML='<div class="hint">连接桌宠后查看当前解锁进度。</div>';
    return;
  }
  $("#stateLevel").textContent=st.level==null?"状态尚未生成":"Lv."+st.level+(st.max_level?" / "+st.max_level:"");
  // 六项状态都摆出来（原来只显示心情/饱食/好感，主人看不到体力、饮水、健康）
  const meters=[
    ["体力",st.strength,"#7aa66f"],
    ["饱食",st.strength_food,"#c59861"],
    ["饮水",st.strength_drink,"#6f9fc0"],
    ["心情",st.feeling,"var(--accent)"],
    ["健康",st.health,"#c47a7a"],
    ["好感",st.likability,"#608c81"],
  ];
  $("#stateBars").innerHTML='<div class="state-metrics"><div><b>'+esc(st.exp??"—")+'</b><small>成长经验</small></div><div><b>'+esc(st.money??"—")+'</b><small>金币</small></div></div>'
    + meters.map(([label,value,color])=>value==null?'<div class="hint">'+label+'暂不可用</div>':todayMeter(label,value,color)).join("");

  const up=st.unlock_progress||{};
  $("#stateUnlock").innerHTML=
      '<div class="state-unlock-count">'+esc(up.unlocked_tools??"—")+' <small>/ '+esc(up.total_tools??"—")+' 个能力</small></div>'
    + todayMeter("解锁进度",Number(up.percent||0),"var(--accent)")
    + '<div class="hint">当前等级 '+esc(up.level||1)+(st.max_level?" / "+esc(st.max_level):"")+' · 已解锁 '+esc(up.unlocked_tools||0)+' / '+esc(up.total_tools||0)+' 个工具</div>';
}

/* ------------------------------------------------------------------
 * Tab 健康与维护：/api/health + /api/maintenance/status
 * ------------------------------------------------------------------ */
/* 记忆 sidecar 的模型状态词（口径见 memory_sidecar/store.py 的 _model_state） */
var MSTATE={idle:"还没加载",absent:"模型没下载",loading:"加载中",ready:"就绪",failed:"加载失败",disabled:"已关闭"};

function renderHealth(h){
  if(!h){ $("#healthKpis").innerHTML='<div class="hint warn">健康数据读取失败。</div>'; return; }
  state.health=h;
  const rl=h.rate_limited||{}, cr=h.crashes||{}, lg=h.ledger||{};
  $("#healthKpis").innerHTML=[
    kpi("429 限流", fmtNum(rl.count||0), rl.last_ts?("最近 "+timeAgo(rl.last_ts)):"没有记录", rl.count?"amber":""),
    kpi("崩溃", fmtNum(cr.count||0), cr.last_ts?("最近 "+timeAgo(cr.last_ts)):"没有记录", cr.count?"warn":""),
    kpi("账本污染", lg.polluted?"是":"否", lg.note||"session_id 看起来正常", lg.polluted?"warn":"green"),
    kpi("data/ 文件数", fmtNum((h.files||[]).length), "文件观测器只看这里"),
  ].join("");
  $("#healthErr").innerHTML = h.error ? '<div class="hint warn" style="margin-top:10px;">'+icon("alert")+' '+esc(h.error)+'</div>' : "";

  const samples=(rl.samples||[]).map(function(s){return ["429 限流",s];})
    .concat((cr.samples||[]).map(function(s){return ["崩溃",s];}));
  $("#healthSamples").innerHTML = samples.length
    ? samples.map(function(x){return '<div class="config-block"><b>'+esc(x[0])+'</b>：'+esc(x[1])+'</div>';}).join("")
    : '<div class="hint ok">'+icon("check")+' 没有限流 / 崩溃记录。</div>';

  const files=h.files||[];
  const HF_SIZE=10;
  function fileIcon(name){
    const ext=name.split(".").pop().toLowerCase();
    if(ext==="jsonl"||ext==="json")return icon("file",13);
    if(ext==="db"||ext==="duckdb")return icon("database",13);
    if(ext==="log"||ext==="txt")return icon("doc",13);
    if(ext==="lock")return icon("lock",13);
    return icon("file",13);
  }
  $("#healthFiles").innerHTML='<thead><tr><th>文件</th><th class="num">大小</th><th class="num">占比</th></tr></thead>'
    + '<tbody>'+paged(files,"healthFiles",HF_SIZE).map(function(f){
      const total=files.reduce((a,x)=>a+(x.bytes||0),0)||1;
      const pct=(f.bytes||0)/total*100;
      const big=(f.bytes||0)>1048576; // >1MB
      return '<tr><td class="name">'+fileIcon(f.name)+' <span style="font-family:Consolas,monospace;font-size:12px;">'+esc(f.name)+'</span></td>'
        + '<td class="num" style="'+(big?'color:var(--amber);font-weight:700;':'')+'">'+fmtBytes(f.bytes)+'</td>'
        + '<td class="num" style="color:var(--faint);font-size:11px;">'+pct.toFixed(1)+'%</td></tr>';
    }).join("")+'</tbody>';
  const hfp=$("#healthFilesPager");
  if(hfp)hfp.innerHTML=pagerBar(files.length,"healthFiles",HF_SIZE,true);

  const ms=h.memory_stats||{}, sc=h.memory_sidecar||{};
  const vec=ms.vector||{}, bm=ms.bm25||{}, rr=ms.rerank||{};
  $("#healthVector").innerHTML=[
    kpi("卡片（真值）", fmtNum(ms.cards||0), "活跃 "+fmtNum(ms.active||0)+" · 过时 "+fmtNum(ms.superseded||0), ms.cards?"green":"warn"),
    kpi("向量索引", vec.enabled===false?"已关闭":(MSTATE[vec.state]||vec.state||"—"), "已索引 "+fmtNum(vec.count||0)+" 行 · "+esc(vec.model||"—"), vec.error?"warn":"green"),
    kpi("BM25 索引", MSTATE[bm.state]||bm.state||"—", "文档 "+fmtNum(bm.docs||0)+" 篇", bm.error?"warn":"green"),
    kpi("精排", rr.enabled===false?"已关闭":(MSTATE[rr.state]||rr.state||"—"), esc(rr.model||"—"), rr.error?"warn":"green"),
  ].join("")+sidecarLine(sc)
    +((ms.degradation||[]).length?('<div class="hint warn" style="margin-top:10px;">'+icon("alert")+' '+esc((ms.degradation||[]).join("；"))+'</div>'):"");
}

function backupLine(r){
  const b=(r&&r.backup)||null;
  if(!b) return "";
  if(b.noop) return '<br>'+icon("info")+' 本次无需备份：'+esc(b.reason||"（不写 data/）");
  if(!b.archive) return b.dir?('<br>备份目录：<span class="name">'+esc(shortPath(b.dir))+'</span>'):"";
  const files=b.files||[];
  let s='<br>'+icon("check")+' 归档：<span class="name">'+esc(shortPath(b.archive))+'</span>'
    +'（'+esc(fmtBytes(b.bytes||0))+'，'+files.length+' 个文件）';
  s+='<br>包含：'+esc(files.join("、")||"—");
  if(b.checkpoints&&b.checkpoints.included===false){
    s+='<br>'+icon("alert")+' '+esc(b.checkpoints.reason||"");
  }
  return s;
}

async function runMaintenance(op, confirmToken, label){
  if(!state.maintOn){
    $("#maintResult").innerHTML='<div class="hint warn">'+icon("alert")+' 维护模式没打开 —— 面板默认只读。</div>';
    return;
  }
  if(op==="state"){await openStateEditor();return;}
  const askMsg = op==="reconciliation"
    ? "确认执行「"+label+"」？\n\n对账只读注册表与文档，不写 data/，本次无需备份。"
    : "确认执行「"+label+"」？\n\n执行前会自动备份这次操作真正会动的文件。";
  if(!window.confirm(askMsg)) return;
  $("#maintResult").innerHTML='<div class="hint">执行中…</div>';
  try{
    let url="/api/maintenance/"+op+"?maintenance=1&confirm="+encodeURIComponent(confirmToken);
    if(op==="backup"){
      const ck=$("#maintIncludeCkpt");
      if(ck&&ck.checked) url+="&include_checkpoints=1";
    }
    const r=await apiRaw(url,{method:"POST"});
    if(r&&r.ok===false)throw new Error(r.error||"操作未完成");
    $("#maintResult").innerHTML='<div class="hint ok">'+icon("check")+' '+esc(label)+' 完成。'
      + backupLine(r)
      + (r&&r.note?'<br>'+esc(r.note):"")+'</div>';
  }catch(e){
    $("#maintResult").innerHTML='<div class="hint warn">'+icon("alert")+' '+esc(label)+' 失败：'+esc(e.message)+'</div>';
  }
}

let stateEditorData=null;
async function readStateEditor(){
  const result=$("#stateEditorResult");
  try{
    stateEditorData=await api("/api/maintenance/state");
    $("#stateEditorFields").innerHTML=stateEditorData.fields.map(f=>'<label>'+esc(f.label)+'<input type="number" required data-state-key="'+esc(f.key)+'" min="'+f.min+'" max="'+f.max+'" step="'+f.step+'" value="'+stateEditorData.values[f.key]+'"></label>').join("");
    result.textContent="修改等级或经验时，另一项会按成长规则同步。";
    $("#stateEditorSave").disabled=false;
  }catch(e){stateEditorData=null;$("#stateEditorSave").disabled=true;result.textContent=e.message;}
}
async function openStateEditor(){
  if(!window.confirm("状态修改仅供开发调试，会改变养成进度、工具解锁、执行预算与主动行为，可能影响正常游玩体验。继续？"))return;
  if(!window.confirm("再次确认：你了解修改的影响，并希望打开状态编辑窗口？保存前会保留当前存档的恢复副本。"))return;
  $("#stateEditor").showModal();
  await readStateEditor();
}
$("#stateEditorClose").onclick=()=>$("#stateEditor").close();
$("#stateEditorReload").onclick=readStateEditor;
$("#stateEditorForm").onsubmit=async event=>{
  event.preventDefault();
  if(!state.maintOn||!stateEditorData){$("#stateEditorResult").textContent="请开启维护模式并重新读取状态";return;}
  const changes={};
  $$("[data-state-key]").forEach(el=>{const key=el.dataset.stateKey,value=Number(el.value);if(value!==stateEditorData.values[key])changes[key]=value;});
  if(!Object.keys(changes).length){$("#stateEditorResult").textContent="没有修改";return;}
  $("#stateEditorSave").disabled=true;
  try{
    const r=await apiRaw("/api/maintenance/state?maintenance=1&confirm=edit-state",{method:"POST",headers:{"content-type":"application/json"},body:JSON.stringify({changes,version:stateEditorData.version})});
    if(!r.ok)throw new Error(r.error||"状态修改失败");
    await readStateEditor();
    $("#stateEditorResult").textContent="已保存，桌宠状态和下一轮决策已同步。";
    todaySignature="";
  }catch(e){$("#stateEditorResult").textContent=e.message;}
  finally{$("#stateEditorSave").disabled=!stateEditorData;}
};

function toggleResult(id,btn){
  const box=$("#"+id);
  const open=box.classList.toggle("expanded");
  btn.textContent=open?"收起 ▴":"展开结果 ▾";
}
function skeletonBlock(n){
  let h="";
  for(let i=0;i<n;i++){
    h+='<div class="skeleton" style="height:14px;margin:9px 0;width:'+(70+((i*13)%25))+'%"></div>';
  }
  return h;
}


/* ------------------------------------------------------------------
 * 决策缓存（会话详情里嵌的桌宠养成反馈）
 * ------------------------------------------------------------------ */
