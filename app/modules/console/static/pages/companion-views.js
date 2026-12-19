"use strict";
// 行为页的翻页数据独立保存。展开多条会话的详情时共用一次日志读取。
let runFeedback=null, feedbackExpires=0;
function loadCompanionCache(){
  if(!runFeedback||Date.now()>=feedbackExpires){
    feedbackExpires=Date.now()+15000;
    runFeedback=api("/api/companion?decision_limit=200&outcome_limit=200").catch(()=>null);
  }
  return runFeedback;
}

function renderCompanionForRun(run,c){
  if(!c){
    return '<div class="hint" style="margin:10px 0;">暂时无法读取桌宠的行为记录。</div>';
  }
  const t0 = run.started_at || 0;
  const t1 = run.finished_at || (Date.now()/1000);
  const inWindow = (r) => r.ts >= t0 - 5 && r.ts <= t1 + 5;
  const threadId = run.meta && run.meta.thread_id;
  const decs = (c.decisions||[]).filter(d => inWindow(d) && (!threadId || d.thread_id === threadId || d.thread_id === "default"));
  const outs = (c.outcomes||[]).filter(o => inWindow(o) && (!threadId || o.thread_id === threadId || o.thread_id === "default"));

  const firstDecision = decs[decs.length-1]; // 接口按时间倒序返回。
  const bands={LOW:"低",MID:"中",HIGH:"高"};
  const qtag = (key,label) => {
    const band=firstDecision?.[key];
    return Object.hasOwn(bands,band)?'<span class="qtag '+band+'">'+label+' '+bands[band]+'</span>':"";
  };

  let dFeeling=0, dFood=0, dFavor=0, dExp=0;
  let lv0=null, lv1=null;
  outs.reverse().forEach(o => {
    dFeeling += o.feeling_delta||0;
    dFood    += o.food_delta||0;
    dFavor   += o.favor_delta||0;
    dExp     += o.exp_delta||0;
    if (lv0===null) lv0 = o.level_before;
    lv1 = o.level_after;
  });
  const arr = (n) => n > 0 ? "+"+n.toFixed(1) : n < 0 ? n.toFixed(1) : "0";
  const lvChg = (lv0!==null && lv1!==null && lv0!==lv1) ? " Lv."+lv0+"→"+lv1 : "";
  const ruleHits = decs.map(d => '<span class="mini-tag" style="margin:2px 4px 2px 0;">'+esc(d.tool)+" "+esc(d.decision)+'</span>').join("");

  if (decs.length === 0 && outs.length === 0){
    return '<div class="hint" style="margin:10px 0;">近期记录中没有与这次会话相关的行为。</div>';
  }

  return '<div class="section-title" data-icon="heart">桌宠养成反馈</div>'
    + '<div class="cs-compact">'
    + (firstDecision?'<div class="cs-block"><b>操作前</b> '+qtag("sat","饱食")+' '+qtag("mood","心情")+' '+qtag("level","等级")+' '+qtag("favor","好感")+'</div>':"")
    + '<div class="cs-block"><b>本次变化</b> · 心情 '+arr(dFeeling)+' · 饱食 '+arr(dFood)+' · 好感 '+arr(dFavor)+' · 经验 '+arr(dExp)+esc(lvChg)+'</div>'
    + (ruleHits ? '<div class="cs-block"><b>命中规则</b> · '+ruleHits+'</div>' : "")
    + '</div>';
}

/* ------------------------------------------------------------------
 * Tab 语音：/api/voice（本机音色 / 情绪参考 / 服务状态）
 * ------------------------------------------------------------------ */
function renderVoice(v){
  if(!v){ $("#voiceErr").innerHTML='<div class="hint warn">语音状态读取失败。</div>'; return; }
  const serviceOn=v.service_enabled!==false;
  const ok=(v.ok!==false);
  $("#voiceTag").textContent = serviceOn?(ok?"已连上":"不可达"):"语音已关闭";
  $("#voiceErr").innerHTML = v.error
    ? '<div class="hint warn" style="margin-bottom:10px;">'+icon("alert")+' '+esc(v.error)+'</div>'
    : "";
  const tts=v.tts||{}, rvc=v.rvc||{};
  $("#voiceKpis").innerHTML=[
    kpi("TTS 合成服务", serviceOn?(tts.cloud?(tts.configured?"云端已配置":"未配置密钥"):(tts.up?"在线":"离线")):"已关闭", esc(tts.detail||tts.url||""), !serviceOn||tts.up||tts.configured?"green":"warn"),
    kpi("音色权重", fmtNum(v.model_count||0), "含训练阶段保存的版本"),
    kpi("情绪参考", fmtNum(v.emotion_count||0), "本机情绪库"),
    kpi("RVC 唱歌", !serviceOn?"已关闭":rvc.runtime_files_ok?"文件齐全":"待恢复",
        esc(rvc.runtime_detail||shortPath(rvc.python||"")), rvc.runtime_files_ok?"green":"warn"),
  ].join("");

  const models=v.models||[];
  const VM_SIZE=10;
  $("#voiceModels").innerHTML = models.length
    ? "<tr><th>音色文件</th><th>大小</th><th>路径</th></tr>"
      + paged(models,"voiceModels",VM_SIZE).map(function(m){
          return "<tr><td>"+esc(m.name)+"</td><td>"+esc(m.size_kb||"")+"</td>"
            + '<td style="font-family:Consolas,monospace;">'+esc(m.path||"")+"</td></tr>";
        }).join("")
    : '<tr><td colspan="3"><div class="hint warn">本机没有音色模型（不会自动下载）。</div></td></tr>';
  const vmp=$("#voiceModelsPager");
  if(vmp)vmp.innerHTML=pagerBar(models.length,"voiceModels",VM_SIZE,true);

  const emo=v.emotions||[];
  $("#voiceEmotions").innerHTML = emo.length
    ? '<div class="kv">'+emo.map(function(e){
        return '<span class="pair"><span class="k">'+esc(e.label||e.name)+'</span>'
          + '<span class="v">'+esc(e.name)+'</span></span>';
      }).join("")+"</div>"
    : '<div class="hint warn">本机没有情绪参考库（'+esc(v.emotion_dir||"")+'）。</div>';

  const rows=[
    ["TTS 合成服务", serviceOn?(tts.up?"在线":"离线"):"已关闭", tts.detail||""],
    ["RVC 解释器", !rvc.python_ok?"未找到":rvc.python_probe==="ok"?"自检通过":
      ["timeout","failed"].includes(rvc.python_probe)?"自检未通过":"已找到", rvc.python||""],
    ["RVC 推理程序", !rvc.program_missing?"未检测":rvc.program_missing.length?"缺少 "+rvc.program_missing.join("、"):"已找到", rvc.root||""],
    ["翻唱程序", !rvc.cover_missing?"未检测":rvc.cover_missing.length?"文件不全":"已找到",
      (rvc.cover_missing||[]).filter(x=>!rvc.program_missing?.includes(x)).join("、")||"与唱歌共用推理环境"],
    ["RVC 唱歌脚本", rvc.sing_script_ok?"就绪":"不在本机", rvc.sing_script||""],
    ["本机音色权重", rvc.weight_ok?"就绪":"音色不在本地", rvc.weight||""],
    ["翻唱下载脚本", rvc.fetch_script_ok?"就绪":"不在本机", rvc.fetch_script||""],
    ["人声分离模型", rvc.separate_model_ok?"就绪":"不在本地（不会自动下载）",
      rvc.separate_model||rvc.separate_model_name||""],
    ["语音产物目录", "—", v.out_dir||""],
    ["搜索后端", "—", v.search_backend||""],
  ];
  $("#voiceServices").innerHTML='<div class="kv">'+rows.map(function(r){
      return '<span class="pair"><span class="k">'+esc(r[0])+'</span>'
        + '<span class="v">'+esc(r[1])+" · "+esc(r[2])+'</span></span>';
    }).join("")+"</div>";
}
