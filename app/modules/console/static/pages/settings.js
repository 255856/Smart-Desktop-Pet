"use strict";
/* ------------------------------------------------------------------
 * Tab 设置：/api/settings（走桌宠进程的控制端口，改完立刻生效）
 * ------------------------------------------------------------------ */
const SETTINGS = {schema:[], values:{}, appearance:{}, avatars:[], editing:"", draft:{}, connected:false, savingPet:false};

function _rowGateReason(item){
  /* 门控：值存了但对当前渲染器/引擎不生效的项，界面上要置灰并说明，
     不能让人以为拖了滑块就改了画面。 */
  const engine=String(SETTINGS.draft.tts_engine??SETTINGS.values["tts_engine"]??"");
  if(item.only_engine&&engine!==item.only_engine){
    return "当前 TTS 引擎是 "+engine+"，此项只在 "+item.only_engine+" 引擎下有效";
  }
  if(item.locked) return item.lock_reason||"此项只读，需改配置文件";
  return "";
}

/* 密钥字段：默认藏起来，旁边一个「小眼睛」按钮点了才显示原值。
   原值按需去后端取 —— 平时接口只给掩码，明文不进页面。 */
function secretFieldHtml(opts){
  const o=opts||{};
  const attrs=['type="password"','data-secret="true"','id="'+esc(o.id)+'"','value="'+esc(o.value||"")+'"',
    'placeholder="'+esc(o.configured?'••••••••':o.placeholder||"")+'"','autocomplete="off"'];
  if(o.configured)attrs.push('title="已配置，留空保留；点击眼睛查看"','data-configured="true"');
  if(o.dataSet)attrs.push('data-set="'+esc(o.dataSet)+'"');
  if(o.disabled)attrs.push("disabled");
  return '<span class="secret-field"><input '+attrs.join(" ")+'>'
    +'<button type="button" class="secret-eye" data-secret-eye="'+esc(o.id)+'"'
    +' data-secret-source="'+esc(o.source||"settings")+'"'
    +(o.section?' data-secret-section="'+esc(o.section)+'"':"")
    +(o.field?' data-secret-field="'+esc(o.field)+'"':"")
    +' aria-label="显示密钥" title="显示 / 隐藏密钥">'+icon("eye",15)+'</button></span>';
}
async function toggleSecretEye(btn){
  const input=document.getElementById(btn.dataset.secretEye);
  if(!input)return;
  if(input.type==="text"){                 // 已经摊开了 → 收回去
    input.type="password";
    btn.classList.remove("on");
    btn.setAttribute("aria-label","显示密钥");
    return;
  }
  btn.disabled=true;
  try{
    let value=input.value;
    if(!value){
      const source=btn.dataset.secretSource;
      const url=source==="config"
        ? "/api/config/secret?section="+encodeURIComponent(btn.dataset.secretSection||"")
          +"&field="+encodeURIComponent(btn.dataset.secretField||"")
        : "/api/settings/secret?key="+encodeURIComponent(input.dataset.set||"");
      const data=await api(url);
      if(!data.ok)throw new Error(data.error||"读取失败");
      value=data.value||"";
      if(!input.isConnected||input.value)return;
      input.dataset.secretOriginal=value;
    }
    input.value=value;
    input.type="text";
    btn.classList.add("on");
    btn.setAttribute("aria-label","隐藏密钥");
    if(!value)companionToast("这一项还没配置密钥");
  }catch(e){companionToast("没能读取密钥："+e.message);}
  finally{btn.disabled=false;}
}

function _setRowControl(item, value, gate){
  const id="set_"+item.key;
  const dis=gate?' disabled':'';
  if(item.type==="bool"){
    return '<label class="switch"><input type="checkbox" id="'+id+'" data-set="'+esc(item.key)+'"'+(value?" checked":"")+dis+'></label>';
  }
  if(item.type==="int"||item.type==="float"){
    const step=item.step||1;
    return '<span class="range-control"><input type="range" id="'+id+'" data-set="'+esc(item.key)+'"'+
      ' min="'+(item.min!=null?item.min:0)+'" max="'+(item.max!=null?item.max:100)+'"'+
      ' step="'+step+'" value="'+esc(value)+'"'+dis+'>'+
      '<span class="num" id="'+id+'_n">'+esc(value)+'</span></span>';
  }
  if(item.type==="secret"){
    return secretFieldHtml({id:id,dataSet:item.key,value:SETTINGS.draft[item.key]||"",
      configured:!!SETTINGS.values[item.key],placeholder:"未配置，请填写当前服务的密钥",source:"settings",disabled:!!gate});
  }
  if(item.options&&item.options.length){
    return '<select id="'+id+'" data-set="'+esc(item.key)+'"'+dis+'>'+
      item.options.map(function(o){
        return '<option value="'+esc(o)+'"'+(String(value)===String(o)?" selected":"")+'>'+esc(item.key==="tts_engine"?VOICE_ENGINE_LABEL[o]||o:o)+'</option>';
      }).join("")+'</select>';
  }
  const suggestions=item.suggestions||[];
  return '<input type="text" id="'+id+'" data-set="'+esc(item.key)+'" value="'+esc(value)+'"'+dis+
    (suggestions.length?' list="'+id+'_options"':'')+'>'+
    (suggestions.length?'<datalist id="'+id+'_options">'+suggestions.map(v=>'<option value="'+esc(v)+'"></option>').join("")+'</datalist>':'');
}

function renderSettings(){
  const groups={appearance:[],interaction:[],behavior:[],other:[],voice:[],model:[],interface:[]};
  SETTINGS.schema.forEach(item=>{
    if(item.key==="ui_theme")return;
    const engine=SETTINGS.draft.tts_engine??SETTINGS.values.tts_engine;
    if(item.group==="语音"&&item.only_engine&&item.only_engine!==engine)return;
    let target=item.group==="界面"?"interface":item.group==="语音"?"voice":item.group==="模型"?"model":item.group==="行为"?"behavior":item.group==="Live2D"||item.group==="帧时长"?"interaction":"appearance";
    groups[target].push(item);
  });
  const containers={appearance:"appearanceSettingsGroups",interaction:"interactionSettingsGroups",behavior:"behaviorSettingsGroups",other:"otherRendererGroups",voice:"voiceSettingsGroups",model:"modelSettingsGroups",interface:"uiSettingsGroups"};
  Object.keys(groups).forEach(group=>{
    const items=groups[group];
    const container=document.getElementById(containers[group]);
    const expanded=container.querySelector('.settings-more')?.open;
    const basicKeys=group==="model"?["model_base_url","model_api_key","model_name"]:group==="voice"?["voice_service_enabled","voice_input_enabled","wake_word_enabled","wake_words","read_voice_replies","tts_enabled","tts_engine","current_voice","xiaomi_base_url","xiaomi_api_key","xiaomi_model","minimax_base_url","minimax_api_key","minimax_model","openai_tts_base_url","openai_tts_api_key","openai_tts_model"]:null;
    function rows(list){return list.map(item=>{
      const v=Object.prototype.hasOwnProperty.call(SETTINGS.draft,item.key)?SETTINGS.draft[item.key]:SETTINGS.values[item.key];
      const gate=_rowGateReason(item);
      const hint=SETTING_HINT[item.key]||"";
      const description=item.key==="live2d_idle_fps"?'<small id="idleFpsHint"></small>':hint?'<small>'+esc(hint)+'</small>':"";
      return '<div class="set-row"><label class="lbl" for="set_'+esc(item.key)+'">'+esc(SETTING_LABEL[item.key]||item.label)+(item.restart&&!item.locked?'<span class="restart">重启生效</span>':'')+description+'</label>'+_setRowControl(item,v,!!gate)+'</div>'+(gate&&group!=="other"?'<div class="hint">'+esc(gate)+'</div>':'');
    }).join("");}
    const basic=basicKeys?items.filter(i=>basicKeys.includes(i.key)):items;
    const advanced=basicKeys?items.filter(i=>!basicKeys.includes(i.key)):[];
    container.innerHTML=items.length?'<div class="set-card">'+rows(basic)+(advanced.length?'<details class="surface-details settings-more"'+(expanded?' open':'')+'><summary>'+(group==="model"?"超时、回复长度与高级参数":"引擎音色与参考音频")+'</summary>'+rows(advanced)+'</details>':"")+'</div>':'<div class="hint">当前没有可配置的项目。</div>';
  });
  updateSettingsDirtyCount();
  updateIdleFpsHint();
  renderVoiceProfiles();

  // 外观（Live2D 分类 chip）
  const ap=SETTINGS.appearance||{};
  if(!ap.available){
    $("#settingsAppearance").innerHTML='<div class="hint">当前不是 Live2D 渲染器，'+
      '外观分类由桌宠右键菜单切换。</div>';
  }else{
    const active=ap.active||[];
    $("#settingsAppearance").innerHTML=(ap.groups||[]).map(function(g){
      const chips=(g.items||[]).map(function(it){
        const on=active.indexOf(it[0])>=0;
        return '<button type="button" class="set-chip'+(on?" on":"")+'" data-l2d="'+esc(g.id)+'" data-l2d-item="'+esc(it[0])+'">'+
          esc(it[1])+'</button>';
      }).join("");
      return '<div class="set-card" style="margin-bottom:12px;"><h4>'+esc(g.label)+'</h4>'+
        '<div class="set-chips">'+chips+'</div></div>';
    }).join("")+
      '<button type="button" class="btn" data-l2d-reset="1">复位全部外观</button>';
  }

  // 头像
  const av=SETTINGS.avatars||[];
  $("#settingsAvatars").innerHTML=av.length
    ? '<div class="set-avatars">'+av.map(function(a){
        return '<button type="button" class="set-avatar'+(a.path===SETTINGS.values.bot_avatar_path?" on":"")+'" aria-pressed="'+String(a.path===SETTINGS.values.bot_avatar_path)+'" aria-label="'+esc(a.name)+'" data-avatar="'+esc(a.path)+'"'+
          ' title="'+esc(a.group+" · "+a.name)+'"'+
          ' style="background-image:url(\'/api/avatar?path='+encodeURIComponent(a.path)+'\')"></button>';
      }).join("")+'</div>'
    : '<div class="hint">还没有自定义头像。</div>';
  $("#settingsAvatars").insertAdjacentHTML("beforeend", '<div class="today-actions"><label class="btn" for="avatarUpload">上传头像</label><input type="file" id="avatarUpload" accept="image/png,image/jpeg,image/webp" hidden><span class="hint">PNG / JPEG / WebP，最大 5 MB</span></div>');
  $("#avatarUpload").addEventListener("change", async event=>{
    const file=event.target.files[0];
    if(!file)return;
    if(file.size>5*1024*1024){companionToast("头像不能超过 5 MB");return;}
    event.target.disabled=true;
    try{
      const response=await fetch("/api/avatar",{method:"POST",headers:{"content-type":"application/octet-stream"},body:file});
      const result=await response.json();
      if(!response.ok)throw new Error(result.detail||"头像上传失败");
      todaySignature="";
      await Promise.all([loadSettings(),loadToday(true)]);
      companionToast("头像已更新");
    }catch(error){companionToast(error.message);event.target.disabled=false;event.target.value="";}
  });

  renderL2dModels();
  renderL2dScenes();
  renderL2dActions();
}

/* ---- Live2D：模型 / 场景 / 动作 ---- */
function _l2d(){
  return SETTINGS.appearance||{};
}

function renderL2dModels(){
  const ap=_l2d();
  const models=ap.models||[];
  // 以渲染器实际加载的模型为准，异步切换过程中同时显示所选模型。
  if(!models.length){
    $("#settingsModels").innerHTML='<div class="hint">没找到可用模型（assets/live2d 下没有 *.model3.json）。</div>';
    return;
  }
  const cur=ap.currentModel||"";
  const cfg=ap.configuredModel||"";
  const name=path=>models.find(m=>m.path===path)?.name||path;
  let html='<div class="set-models">'+models.map(m=>{
    const current=m.path===cur;
    return '<button type="button" class="set-model'+(current?" on":"")+'" aria-pressed="'+current+
      '" title="'+esc(m.path)+'" data-model="'+esc(m.path)+'">'+esc(m.name||m.path)+(current?" · 当前":"")+'</button>';
  }).join("")+'</div>';
  if(ap.modelMismatch){
    html+='<div class="hint warn">'+icon("alert")+' 正在使用 '+esc(name(cur))+'，已选择 '+esc(name(cfg))+'。</div>';
  }else if(ap.current===false){
    html+='<div class="hint">选择模型后立即加载。每个模型单独保存场景。</div>';
  }
  $("#settingsModels").innerHTML=html;
}

function sceneMotionPicker(key, bundle, ap){
  const items=ap.sceneMotions||[];
  if(!items.length) return ap.illustrations?.length
    ? '<p class="hint">请重启桌宠和控制台后再配置动作。</p>' : "";
  const current=bundle.motion||"";
  const options=[{id:"",name:key.startsWith("action:")?"仅用外观":"跟随默认"},{id:"none",name:"不播放"},...items];
  return '<fieldset class="scene-motion"><legend>动作（单选）</legend><div class="set-toggle-grid">'+
    options.map(item=>'<label><input type="radio" name="motion-'+esc(key)+'" data-bk="'+esc(key)+
      '" data-bd="motion" value="'+esc(item.id)+'"'+(item.id===current?' checked':'')+'>'+
      '<span class="set-chip">'+esc(item.name)+'</span></label>').join("")+'</div>'+
    '<div class="hint">播放时暂时收起冲突的手势和装扮。「不播放」仍会应用所选外观。</div></fieldset>';
}

function renderL2dScenes(){
  const ap=_l2d();
  const scenes=ap.scenes||[];
  if(!ap.available){
    $("#bindingGroups").innerHTML="";
    $("#settingsActions").hidden=true;
    $("#settingsScenes").innerHTML='<div class="hint">当前不是 Live2D 渲染器，没有场景可配。</div>';
    return;
  }
  const groups={};
  $("#bindingGroups").innerHTML="";
  $("#settingsActions").hidden=false;
  scenes.forEach(function(s){ (groups[s.group]=groups[s.group]||[]).push(s); });
  const tabs=[...Object.keys(groups),"工具与模型","自定义动作"];
  if(!tabs.includes(SETTINGS.bindingGroup))SETTINGS.bindingGroup=groups["状态"]?"状态":tabs[0];
  $("#bindingGroups").innerHTML=tabs.map(group=>{
    const selected=group===SETTINGS.bindingGroup;
    return '<button type="button" class="set-chip'+(selected?" on":"")+'" aria-pressed="'+selected+
      '" data-binding-group="'+esc(group)+'">'+esc(group)+'</button>';
  }).join("");
  $("#settingsActions").hidden=!!groups[SETTINGS.bindingGroup];
  let html="";
  Object.keys(groups).forEach(function(g){
    if(g!==SETTINGS.bindingGroup)return;
    html+='<div class="set-card" style="margin-bottom:12px;"><h4>'+esc(g)+'</h4>';
    groups[g].forEach(function(s){
      const base=(ap.sceneMotions||[]).find(item=>item.id===s.id);
      let summary=s.summary||"";
      const eat= s.id==="fed"&&!s.overridden && (ap.actions||[]).find(a=>a.hook==="eat");
      if(eat)summary="沿用喂食绑定 · "+eat.name;
      else if(base&&!s.bundle?.motion){
        const label="默认动作·"+base.name+(base.covered?"（手势或装扮优先）":"");
        summary=label+(summary&&summary!=="默认（不改变）"?" · "+summary:"");
      }
      html+='<div class="set-scene"><div class="lft"><span class="nm">'+esc(s.title)+'</span>'+
        '<span class="sum">'+esc(summary)+'</span></div><div class="rgt">'+
        '<span class="tag'+(s.overridden?" over":"")+'">'+
          (s.overridden?"已自定义":(s.kind==="transient"?"一次性":"持续"))+'</span>'+
        '<button type="button" class="set-mini" data-scene-edit="'+esc(s.id)+'">配置</button>'+
        (s.overridden?'<button type="button" class="set-mini danger" data-scene-reset="'+esc(s.id)+'">恢复</button>':"")+
        '</div></div>';
      if(SETTINGS.editing==="scene:"+s.id){
        html+=_bundleEditor("scene:"+s.id,s.title+" · 配置",s.bundle,s.kind==="transient");
      }
    });
    html+='</div>';
  });
  $("#settingsScenes").innerHTML=html;
}

function renderL2dActions(){
  const ap=_l2d();
  const actions=ap.actions||[];
  const modelActions=ap.modelActions||[];
  if(!ap.available){
    $("#settingsActions").innerHTML='<div class="hint">当前不是 Live2D 渲染器。</div>';
    return;
  }
  let html='<div class="set-card">';
  if(SETTINGS.bindingGroup==="工具与模型"){
    html+='<h4>工具与模型</h4><p class="hint">绑定后优先播放自定义动作。实际投喂优先使用「状态」中的投喂成功配置。</p>';
    for(const hook of ap.hooks||[]){
      if(!hook.key)continue;
      const a=actions.find(item=>item.hook===hook.key);
      const base=modelActions.find(item=>item.key===hook.key);
      const title=base?.label&&base.label!==hook.key?base.label:hook.label;
      const summary=a?a.name+" · "+a.summary:hook.key==="eat"?"沿用投喂成功":base?.summary||"未绑定";
      html+='<div class="set-scene"><div class="lft"><span class="nm">'+esc(title)+'</span>'+
        '<span class="sum">'+esc(summary)+'</span></div><div class="rgt">'+
        '<span class="tag">'+esc(hook.key)+'</span>'+
        (base||a?'<button type="button" class="set-mini" data-model-action-play="'+esc(hook.key)+'">播放</button>':"")+
        '<button type="button" class="set-mini" data-bind-hook="'+esc(hook.key)+'">'+(a?"编辑":"绑定")+'</button>'+
        '</div></div>';
      if(SETTINGS.editing==="hook:"+hook.key)html+=_actionEditor(a,hook);
    }
    $("#settingsActions").innerHTML=html+"</div>";
    return;
  }
  if(SETTINGS.bindingGroup!=="自定义动作"){
    $("#settingsActions").innerHTML="";
    return;
  }
  html+='<h4>自定义动作</h4><p class="hint">选择「仅手动播放」可解除绑定并保留动作。</p>';
  actions.forEach(function(a){
    html+='<div class="set-scene"><div class="lft"><span class="nm">'+esc(a.name)+'</span>'+
      '<span class="sum">'+esc(a.summary||"")+'</span></div><div class="rgt">'+
      '<span class="tag">'+esc(_hookLabel(a.hook))+'</span>'+
      '<button type="button" class="set-mini" data-action-play="'+esc(a.id)+'">播放</button>'+
      '<button type="button" class="set-mini" data-action-edit="'+esc(a.id)+'">编辑</button>'+
      '<button type="button" class="set-mini danger" data-action-del="'+esc(a.id)+'">删除</button>'+
      '</div></div>';
    if(SETTINGS.editing==="action:"+a.id){
      html+=_actionEditor(a);
    }
  });
  html+='<div class="row" style="margin-top:12px;">'+
    '<button type="button" class="btn" data-action-new="1">＋ 新建动作</button></div>';
  if(SETTINGS.editing==="action:new")html+=_actionEditor(null);
  html+='</div>';
  $("#settingsActions").innerHTML=html;
}

function _hookLabel(hook){
  if(!hook)return "仅手动";
  const hooks=_l2d().hooks||[];
  const hit=hooks.filter(function(h){return h.key===hook;})[0];
  return hit?hit.label:hook;
}

/* 场景配置（表情、发型、动作单选 / 三类装扮多选 / 时长）
   withActions=false 时只渲染字段，交给外层编辑器统一放按钮 */
function _bundleEditor(key,title,bundle,withHold,withActions){
  const ap=_l2d();
  const groups=ap.groups||[];
  const emotion=groups.filter(function(g){return g.kind==="emotion";})[0];
  const hair=groups.filter(function(g){return g.kind==="hairstyle";})[0];
  const toggles=groups.filter(function(g){return g.kind!=="emotion"&&g.kind!=="hairstyle";});
  bundle=bundle||{emotion:"",hairstyle:"",toggles:[],hold_ms:0};
  let html='<div class="set-editor'+(withActions===false?" plain":"")+'"><h5>'+esc(title)+'</h5>';
  if(emotion){
    html+='<div class="set-field"><span class="cap">表情</span><select data-bd="emotion" data-bk="'+esc(key)+'">'+
      '<option value=""'+(bundle.emotion?"":" selected")+'>不改变（保持当前）</option>'+
      '<option value="natural"'+(bundle.emotion==="natural"?" selected":"")+'>恢复自然（普通眼）</option>'+
      (emotion.items||[]).filter(function(it){return it[0]!=="__default__";}).map(function(it){
        return '<option value="'+esc(it[0])+'"'+(bundle.emotion===it[0]?" selected":"")+'>'+esc(it[1])+'</option>';
      }).join("")+'</select></div>';
  }
  if(hair){
    html+='<div class="set-field"><span class="cap">发型</span><select data-bd="hairstyle" data-bk="'+esc(key)+'">'+
      '<option value=""'+(bundle.hairstyle?"":" selected")+'>不改变（保持当前）</option>'+
      (hair.items||[]).map(function(it){
        const label=it[0]==="__default__"?"默认发型":it[1];
        return '<option value="'+esc(it[0])+'"'+(bundle.hairstyle===it[0]?" selected":"")+'>'+esc(label)+'</option>';
      }).join("")+'</select></div>';
  }
  html+=sceneMotionPicker(key,bundle,ap);
  toggles.forEach(function(g){
    html+='<div class="set-field"><span class="cap">'+esc(g.label)+'</span></div>'+
      '<div class="set-toggle-grid" data-tg="'+esc(g.id)+'" data-bk="'+esc(key)+'">'+
      (g.items||[]).map(function(it){
        const on=(bundle.toggles||[]).indexOf(it[0])>=0;
        return '<button type="button" class="set-chip'+(on?" on":"")+'"'+(on?" data-original-on":"")+' data-tg-item="'+esc(it[0])+'">'+esc(it[1])+'</button>';
      }).join("")+'</div>';
  });
  if(withHold){
    html+='<div class="set-field"><span class="cap">持续时长</span>'+
      '<input type="number" data-bd="hold_ms" data-bk="'+esc(key)+'" value="'+esc(bundle.hold_ms||1600)+'" step="200" min="400" max="15000"> 毫秒</div>';
  }
  if(withActions!==false){
    html+='<div class="row"><button type="button" class="btn" data-bd-preview="'+esc(key)+'">预览效果</button>'+
      '<button type="button" class="btn" data-bd-save="'+esc(key)+'">保存场景</button>'+
      '<button type="button" class="btn" data-bd-cancel="1">取消</button></div>';
  }
  html+='</div>';
  return html;
}

function _actionEditor(a,hook){
  const hooks=_l2d().hooks||[];
  const cur=a||{name:hook?.label||"",hook:hook?.key||"",bundle:{emotion:"",hairstyle:"",toggles:[],hold_ms:1600},hold_ms:1600};
  const key="action:"+(a?a.id:"new");
  let html='<div class="set-editor"><h5>'+(a?"编辑动作":"新建动作")+'</h5>';
  html+='<div class="set-field"><span class="cap">名称</span>'+
    '<input type="text" data-act="name" value="'+esc(cur.name)+'" placeholder="例如：打招呼"></div>';
  html+='<div class="set-field"><span class="cap">触发方式</span><select data-act="hook">'+
    hooks.map(function(h){
      const used=h.key&&(_l2d().actions||[]).some(item=>item.hook===h.key&&item.id!==cur.id);
      return '<option value="'+esc(h.key)+'"'+(cur.hook===h.key?" selected":"")+(used?" disabled":"")+
        '>'+esc(h.label)+(used?"（已绑定）":"")+'</option>';
    }).join("")+'</select></div>';
  html+=_bundleEditor(key,"动作外观",cur.bundle,true,false);
  html+='<div class="row"><button type="button" class="btn" data-bd-preview="'+esc(key)+'">预览效果</button>'+
    '<button type="button" class="btn" data-act-save="'+esc(key)+'">保存动作</button>'+
    '<button type="button" class="btn" data-act-cancel="1">取消</button></div>';
  html+='</div>';
  return html;
}

/* 编辑器里的当前取值 */
function _bundleOf(key){
  const out={emotion:"",hairstyle:"",toggles:[],hold_ms:0};
  $$("[data-bk]").forEach(function(el){
    if(el.dataset.bk!==key || (el.type==="radio"&&!el.checked))return;
    if(el.dataset.bd)out[el.dataset.bd]=(el.dataset.bd==="hold_ms")?Number(el.value||0):el.value;
  });
  $$("[data-tg][data-bk]").forEach(function(g){
    if(g.dataset.bk!==key)return;
    const picked=[];
    $$("[data-tg-item]",g).forEach(function(c){
      if(c.classList.contains("on"))picked.push(c.dataset.tgItem);
    });
    out.toggles=(out.toggles||[]).concat(picked);
  });
  return out;
}

function _collectSettings(scope="pet"){
  const out={};
  SETTINGS.schema.forEach(item=>{
    const match=scope==="voice"?item.group==="语音":scope==="model"?item.group==="模型":scope==="interface"?item.group==="界面":!["语音","模型","界面"].includes(item.group);
    if(match&&Object.prototype.hasOwnProperty.call(SETTINGS.draft,item.key)&&!_rowGateReason(item))out[item.key]=SETTINGS.draft[item.key];
  });
  return out;
}
function updateSettingsDirtyCount(){
  const count=Object.keys(_collectSettings("pet")).length;
  $("#settingsDirtyCount").textContent=count?count+" 项修改未保存":SETTINGS.connected===false?"桌宠未连接":"";
  $("#settingsReload").textContent=count?"放弃修改":"重新读取";
  $("#settingsReload").disabled=!!SETTINGS.savingPet;
  $("#settingsSave").disabled=!count||SETTINGS.connected===false||!!SETTINGS.savingPet;
}
async function reloadPetSettings(){
  const keys=Object.keys(_collectSettings("pet"));
  if(keys.length&&!confirm("放弃桌宠设置中尚未保存的 "+keys.length+" 项修改？"))return;
  for(const key of keys)delete SETTINGS.draft[key];
  if(keys.length)renderSettings();
  await loadSettings();
}
function updateIdleFpsHint(){
  const hint=$("#idleFpsHint");
  if(!hint)return;
  const limit=Number(SETTINGS.draft.max_fps??SETTINGS.values.max_fps);
  const idle=Number(SETTINGS.draft.live2d_idle_fps??SETTINGS.values.live2d_idle_fps);
  hint.textContent=idle>limit?"受渲染帧率限制，待机上限为 "+limit+" 帧/秒。":"静置 4 秒后生效。调低可减少待机绘制。";
}
function captureSettingsDraft(el){
  if(!el.dataset.set||el.disabled)return;
  const key=el.dataset.set;
  const value=el.type==="checkbox"?el.checked:el.type==="range"||el.type==="number"?Number(el.value):el.value;
  const old=SETTINGS.values[key];
  if(String(value)===String(old)||(el.dataset.secret&&(!value||value===el.dataset.secretOriginal)))delete SETTINGS.draft[key];
  else SETTINGS.draft[key]=value;
  if(key==="max_fps"||key==="live2d_idle_fps")updateIdleFpsHint();
  updateSettingsDirtyCount();
}

async function loadSettings(note){
  const tag=$("#settingsTag");
  try{
    const data=await api("/api/settings");
    SETTINGS.connected=!!data.connected;
    SETTINGS.schema=data.schema||[];
    SETTINGS.values=data.values||{};
    if(data.connected&&["light","dark","system"].includes(SETTINGS.values.ui_theme)){themeMode=SETTINGS.values.ui_theme;applyTheme();}
    SETTINGS.appearance=data.appearance||{};
    SETTINGS.avatars=data.avatars||[];
    tag.textContent=data.connected?"桌宠已连上":"桌宠没连上";
    tag.className="mini-tag"+(data.connected?"":" warn");
    if(!data.connected){
      $("#settingsErr").innerHTML='<div class="hint warn" style="margin-bottom:10px;">'+icon("alert")+
        ' 桌宠未连接。启动桌宠后，点“重新读取”。</div>';
    }else{
      $("#settingsErr").innerHTML=note?'<div class="hint ok" style="margin-bottom:10px;">'+icon("check")+' '+esc(note)+'</div>':"";
    }
    if(SETTINGS.values._recovery_warning){
      $("#settingsErr").innerHTML+='<div class="hint warn">'+icon("alert")+' '+esc(SETTINGS.values._recovery_warning)+'</div>';
    }
    renderSettings();
    document.getElementById("voicePreviewButton").disabled=!data.connected||SETTINGS.values.voice_service_enabled===false;
  }catch(e){
    SETTINGS.connected=false;
    updateSettingsDirtyCount();
    tag.textContent="读取失败";
    tag.className="mini-tag warn";
    $("#settingsErr").innerHTML='<div class="hint warn">'+icon("alert")+' '+esc(e.message)+'</div>';
  }
}

async function watchTtsRebuild(targetId="settingsErr"){
  /* TTS 重建是桌宠后台线程做的：轮询几次状态，
     失败时把原因显示出来，别只显示「已生效」。 */
  for(let i=0;i<16;i++){
    await new Promise(function(res){setTimeout(res,500);});
    let data;
    try{ data=await api("/api/settings"); }catch(e){ return; }
    SETTINGS.values=data.values||{};
    const rs=SETTINGS.values["_tts_rebuild"]||{};
    if(rs.state==="rebuilding") continue;
    if(rs.state==="failed"){
      document.getElementById(targetId).innerHTML='<div class="hint warn">'+icon("alert")+
        ' 设置已保存，但语音引擎重建失败：'+esc(rs.error||"未知原因")+
        '（继续使用原引擎）</div>';
    }else if(rs.state==="ok"){
      document.getElementById(targetId).innerHTML='<div class="hint ok">'+icon("check")+
        ' 设置已生效（语音引擎已切换）</div>';
    }
    return;
  }
}

async function saveSettings(scope="pet"){
  const btn=document.getElementById(scope==="voice"?"voiceSettingsSave":scope==="model"?"modelSettingsSave":scope==="interface"?"uiSettingsSave":"settingsSave");
  const errorBox=document.getElementById(scope==="voice"?"voiceSettingsErr":scope==="model"?"modelSettingsErr":scope==="interface"?"uiSettingsErr":"settingsErr");
  const submitted=_collectSettings(scope);
  if(scope==="pet"){
    if(!SETTINGS.connected||SETTINGS.savingPet||!Object.keys(submitted).length)return;
    SETTINGS.savingPet=true;
    updateSettingsDirtyCount();
  }
  btn.disabled=true;
  try{
    const r=await apiRaw("/api/settings",{method:"POST",
      headers:{"content-type":"application/json"},
      body:JSON.stringify({changes:submitted})});
    if(r&&r.ok){
      (r.applied||[]).forEach(key=>{if(Object.is(SETTINGS.draft[key],submitted[key]))delete SETTINGS.draft[key];});
      const restart=(r.restart||[]).length;
      const note=restart?"已保存，"+restart+" 项需重启桌宠后生效。":"设置已保存";
      await loadSettings(scope==="pet"?note:null);
      const applied=(r.applied||[]);
      const ttsTouched=applied.some(function(k){
        return k==="voice_service_enabled"||k.indexOf("tts_")===0||k.indexOf("gptsovits_")===0||
          k.indexOf("minimax_")===0||k.indexOf("xiaomi_")===0||k.indexOf("openai_tts_")===0||k==="current_voice";});
      if(scope!=="pet")errorBox.textContent=SETTINGS.connected?note:"已保存，暂时无法确认桌宠状态。";
      if(ttsTouched) watchTtsRebuild(errorBox.id);
    }else{
      errorBox.innerHTML='<div class="hint warn">'+icon("alert")+' '+
        esc((r&&(r.error||"保存失败"))||"保存失败")+'</div>';
    }
  }catch(e){
    errorBox.innerHTML='<div class="hint warn">'+icon("alert")+' '+esc(e.message)+'</div>';
  }finally{
    if(scope==="pet"){
      SETTINGS.savingPet=false;
      updateSettingsDirtyCount();
    }else btn.disabled=false;
  }
}

async function settingsAction(action, params){
  try{
    const r=await apiRaw("/api/settings/action",{method:"POST",
      headers:{"content-type":"application/json"},
      body:JSON.stringify({action:action,params:params||{}})});
    if(r&&r.ok){
      if(action==="live2d_action_play"||action==="live2d_model_action_play")return;
      if(action==="live2d_preview"){
        companionToast("正在桌宠上预览");
        return;
      }
      if(action==="reset_defaults"){
        SETTINGS.schema.filter(item=>item.group!=="模型").forEach(item=>delete SETTINGS.draft[item.key]);
      }
      // 配置类动作做完就收起编辑器（场景/动作保存后不用再手动关）
      if(action==="live2d_switch_model"){
        SETTINGS.editing="";
        companionToast(r.note||"正在加载模型");
      }else if(action.indexOf("live2d_scene_")===0||action.indexOf("live2d_action_")===0){
        SETTINGS.editing="";
        companionToast(action.endsWith("_reset")?"已恢复默认":action.endsWith("_delete")?"已删除动作":"动作配置已保存");
      }
      await loadSettings(r.note?r.note:null);
      if(action==="set_avatar"){todaySignature="";await loadToday(true);companionToast("头像已更新");}
    }
    else if(action.startsWith("live2d_")) companionToast(r?.error||r?.note||"操作失败");
    else $("#settingsErr").innerHTML='<div class="hint warn">'+icon("alert")+' '+
      esc((r&&r.error)||"操作失败")+'</div>';
  }catch(e){
    $("#settingsErr").innerHTML='<div class="hint warn">'+icon("alert")+' '+esc(e.message)+'</div>';
  }
}
