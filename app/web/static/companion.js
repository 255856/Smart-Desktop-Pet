const INBOX={category:"all",status:"all",archived:false,offset:0,selected:null,items:[],total:0,revision:0,signature:""};
let todayLoading=false;
let companionToastTimer;
let voiceProfiles=[];
let voiceJobsLoading=false;
let voiceJobsSignature="";
function companionToast(message){
  const el=document.getElementById("actionToast");
  el.textContent=message;el.hidden=false;
  clearTimeout(companionToastTimer);companionToastTimer=setTimeout(()=>el.hidden=true,5000);
}
function inboxCounts(counts){
  const unread=Number(counts.unread||0),badge=document.getElementById("inboxBadge");
  badge.textContent=unread>99?"99+":String(unread);badge.hidden=!unread;
  document.getElementById("headerUnread").textContent=unread?"("+unread+")":"";
}
async function refreshUnread(){
  if(document.hidden)return;
  try{inboxCounts((await api("/api/inbox?limit=1")).counts||{});}catch(_){}
}
async function companionAction(action,params={},button=null){
  if(button)button.disabled=true;
  try{
    const data=await apiRaw("/api/settings/action",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({action,params})});
    if(!data.ok)throw new Error(data.error||"桌宠未连接");
    companionToast(data.message||"已完成");
    return data;
  }catch(e){companionToast(e.message);return null;}
  finally{if(button)button.disabled=false;}
}
let todaySignature="";
function companionAvatar(data, name){
  return data.avatar?'<img class="today-avatar" src="/api/avatar?path='+encodeURIComponent(data.avatar)+'" alt="'+esc(name)+'">':'<div class="today-monogram" aria-hidden="true">'+esc(name.slice(0,1))+'</div>';
}
function todayMeter(label, value, color){
  const number=Number(value),valid=value!=null&&Number.isFinite(number),amount=valid?Math.max(0,Math.min(100,number)):0;
  return '<div class="today-meter"><div><span>'+label+'</span><small>'+(valid?Math.round(number)+' / 100':'暂不可用')+'</small></div><div class="today-meter-track" role="meter" aria-label="'+label+'" aria-valuemin="0" aria-valuemax="100" aria-valuenow="'+amount+'"><span style="width:'+amount+'%;background:var(--'+color+')"></span></div></div>';
}
async function loadToday(){
  if(todayLoading||document.hidden)return;
  todayLoading=true;
  try{
    const data=await api("/api/today"),p=data.pet||{},name=data.character||"桌宠",inbox=data.inbox||{},now=Date.now();
    inboxCounts(inbox.counts||{});
    const signature=JSON.stringify([data,Math.floor(now/60000)]);
    if(document.body.dataset.view==='today')document.getElementById("pageDesc").textContent='不着急。先看看'+name+'，再开始今天的事。';
    if(signature===todaySignature)return;
    const avatar=companionAvatar(data,name),disabled=data.connected?'':' disabled';
    const reminders=(data.reminders||[]).filter(r=>Number.isFinite(Number(r.fire_at))).sort((a,b)=>a.fire_at-b.fire_at),next=reminders[0];
    const minutes=next?Math.ceil((next.fire_at*1000-now)/60000):0;
    const reminder=next?'<div class="next-reminder">'+esc(new Date(next.fire_at*1000).toLocaleTimeString('zh-CN',{hour:'2-digit',minute:'2-digit',hour12:false}))+'</div><p class="reminder-text">'+esc(next.text)+'</p><p class="hint">照顾好自己，也是一件正经事。</p><div class="today-actions"><span class="today-pill">'+(minutes>0?'还有 '+minutes+' 分钟':'已到提醒时间')+'</span><button type="button" class="btn ghost" data-companion="open_chat"'+disabled+'>管理提醒 '+icon('arrow-right')+'</button></div>':'<div class="next-reminder empty">暂时没有提醒</div><p class="hint">'+(data.connected?'在聊天里说「十分钟后提醒我休息」，把小事交给我。':'连接桌宠后，待响铃的提醒会显示在这里。')+'</p><button type="button" class="btn ghost" data-companion="open_chat"'+disabled+'>聊聊今天的安排 '+icon('arrow-right')+'</button>';
    const statuses={ok:'已完成',done:'已完成',success:'已完成',error:'未完成',failed:'未完成',running:'进行中',pending:'等待中',interrupted:'已中断',cancelled:'已取消'};
    const runs=(data.runs||[]).slice(0,2).map(r=>'<button type="button" class="today-conversation" data-run-id="'+esc(r.id)+'"><span class="today-symbol">'+icon('chat')+'</span><span class="today-conversation-copy"><span>'+esc(r.goal||r.user_text||r.input||'一段对话')+'</span><small>'+esc(r.started_at?new Date(r.started_at*1000).toLocaleTimeString('zh-CN',{hour:'2-digit',minute:'2-digit'}):'已保存')+' · '+esc(statuses[runStatus(r)]||r.status||'会话记录')+'</small></span>'+icon('arrow-right')+'</button>').join('');
    const unread=Number((inbox.counts||{}).unread||0),stateAvailable=p.exists!==false&&!p.error;
    document.getElementById("todayContent").innerHTML=
      '<section class="today-card today-hero"><div class="today-hero-copy"><div class="today-caption">A LITTLE COMPANY, EVERY DAY</div><h2>有好好休息吗？<br>我一直都在。</h2><p>'+esc(name)+(data.connected?'在这里，想陪你聊聊。':'暂未连接，回忆和消息依然留在这里。')+'</p><div class="today-actions"><button type="button" class="btn primary" data-companion="open_chat"'+disabled+'>和我聊聊</button><button type="button" class="btn" data-go="settings">看看桌宠</button></div></div><img class="today-art" src="/static/companion-art.jpg" alt="" aria-hidden="true"></section>'+
      '<section class="panel today-card today-reminder"><div class="today-heading"><h2>下一个提醒</h2>'+icon('clock')+'</div>'+reminder+'</section>'+
      '<section class="today-daily"><div class="today-heading"><h2>陪伴小事</h2><span class="hint">今天想做什么？</span></div><div class="today-quick"><button type="button" class="btn" data-companion="open_chat"'+disabled+'>'+icon('chat')+'聊一会儿</button><button type="button" class="btn" data-companion="open_pet_panel"'+disabled+'>'+icon('cup')+'喂点好吃的</button><button type="button" class="btn" data-go="voice">'+icon('voice')+'听听声音</button><button type="button" class="btn" data-companion="checkin"'+(data.checked_in?' disabled':disabled)+'>'+icon('gift')+(data.checked_in?'今日已签到':'每日签到')+'</button></div><section class="panel today-card today-recent"><div class="today-heading"><h2>最近的对话</h2><button type="button" class="btn ghost" data-go="runs">全部记录 '+icon('arrow-right')+'</button></div>'+(runs||'<p class="hint today-blank">还没有会话记录。从一句问候开始吧。</p>')+'</section></section>'+
      '<section class="panel today-card today-status"><div class="today-heading"><h2>桌宠的小状态</h2><span class="today-pill">'+(stateAvailable&&p.level!=null?'Lv. '+esc(p.level):'待连接')+'</span></div>'+todayMeter('心情',stateAvailable?p.feeling:null,'accent')+todayMeter('体力',stateAvailable?p.strength:null,'green')+todayMeter('饱食',stateAvailable?p.strength_food:null,'amber')+'<div class="today-status-footer"><span class="hint">'+(unread?'还有 '+unread+' 条未读消息':'消息都安顿好啦')+'</span><button type="button" class="btn ghost" data-go="inbox">去看看 '+icon('arrow-right')+'</button></div></section>';
    document.getElementById("todayDate").textContent=new Date().toLocaleDateString('zh-CN',{month:'long',day:'numeric',weekday:'long'});
    const preview=document.getElementById("petPreview");
    if(preview)preview.innerHTML='<div class="pet-preview-stage">'+avatar+'<span class="today-pill">当前角色头像</span></div><div class="pet-preview-caption"><div><b>'+esc(name)+'</b><p>'+(data.connected?'陪你度过今天':'桌宠暂未连接')+'</p></div><button type="button" class="btn ghost" data-go="state">状态与成长 '+icon('arrow-right')+'</button></div>';
    document.getElementById("sidebarCompanion").innerHTML=avatar+'<div><b>'+esc(name)+'</b><small>陪你度过今天</small></div>';
    todaySignature=signature;
  }finally{todayLoading=false;}
}
async function loadInbox(){
  const revision=++INBOX.revision;
  document.querySelectorAll("#inboxCategories [data-category]").forEach(b=>{
    const active=b.dataset.category===INBOX.category;
    b.classList.toggle("active",active);b.setAttribute("aria-selected",String(active));
  });
  document.getElementById("inboxStatus").value=INBOX.status;
  document.getElementById("inboxArchived").checked=INBOX.archived;
  const email=INBOX.category==="email";
  document.getElementById("inboxShell").hidden=email;
  document.getElementById("mailDisconnected").hidden=!email;
  if(email)return loadMail();
  const query=new URLSearchParams({category:INBOX.category,status:INBOX.status,archived:String(INBOX.archived),offset:String(INBOX.offset),limit:"30"});
  const data=await api("/api/inbox?"+query);
  if(revision!==INBOX.revision)return;
  INBOX.items=data.items||[];INBOX.total=data.total||0;inboxCounts(data.counts||{});
  if(INBOX.offset&&INBOX.offset>=INBOX.total){INBOX.offset=Math.max(0,Math.floor((INBOX.total-1)/30)*30);return loadInbox();}
  const signature=JSON.stringify([query.toString(),INBOX.selected,data]);
  if(signature===INBOX.signature)return;
  INBOX.signature=signature;
  renderInboxList();
  const selected=INBOX.items.find(n=>n.id===INBOX.selected);
  renderInboxDetail(selected);
}
function renderInboxList(){
  const labels={reminder:"提醒",task:"任务",system:"系统",email:"邮件"};
  document.getElementById("inboxList").innerHTML=INBOX.items.length?INBOX.items.map(n=>'<button type="button" class="inbox-row'+(n.id===INBOX.selected?' active':'')+'" data-notification="'+esc(n.id)+'" aria-pressed="'+String(n.id===INBOX.selected)+'"><b>'+(!n.read_at?'<span class="inbox-unread" aria-label="未读"></span>':'')+esc(n.title)+'</b><p>'+esc(n.body)+'</p><small>'+labels[n.category]+' · '+(n.handled_at?'已处理':'待处理')+' · '+esc(new Date(n.created_at*1000).toLocaleString())+'</small></button>').join(""):'<div class="inbox-empty"><h3>'+ (INBOX.archived?'没有归档消息':'暂无符合条件的消息')+'</h3><p>提醒与任务结果会保存在收件箱。</p></div>';
  document.getElementById("inboxPager").innerHTML=INBOX.total>30?'<div class="pager"><span class="pg-info">'+(INBOX.offset+1)+'–'+Math.min(INBOX.offset+30,INBOX.total)+' / '+INBOX.total+'</span><div class="pg-btns"><button type="button" data-inbox-page="-1"'+(!INBOX.offset?' disabled':'')+'>上一页</button><button type="button" data-inbox-page="1"'+(INBOX.offset+30>=INBOX.total?' disabled':'')+'>下一页</button></div></div>':'';
}
function renderInboxDetail(n){
  const detail=document.getElementById("inboxDetail");
  if(!n){detail.innerHTML='<div class="inbox-empty">选择一条消息，查看详情。阅读和处理分别记录。</div>';return;}
  detail.innerHTML='<h2>'+esc(n.title)+'</h2><div class="inbox-meta">'+esc(n.source)+' · '+esc(new Date(n.created_at*1000).toLocaleString())+' · '+(n.read_at?'已读':'未读')+' · '+(n.handled_at?'已处理':'待处理')+'</div><div class="message-body">'+esc(n.body)+'</div><div class="today-actions">'+
    '<button type="button" class="btn primary" data-inbox-action="'+(n.handled_at?'reopen':'handle')+'">'+(n.handled_at?'重新待处理':'标为已处理')+'</button>'+
    (n.category==='reminder'&&!n.handled_at?'<button type="button" class="btn" data-inbox-action="snooze">5 分钟后提醒</button>':'')+
    (n.category==='email'&&(n.metadata.mail_id||n.metadata.outbox_id)?'<button type="button" class="btn" data-open-mail="'+esc(n.metadata.mail_id||n.metadata.outbox_id)+'" data-mail-folder="'+(n.metadata.outbox_id?'outbox':'inbox')+'">查看邮件</button>':'<button type="button" class="btn" data-go="'+esc(n.target)+'">'+(n.category==='task'?'查看任务':'前往相关页面')+'</button>')+
    '<button type="button" class="btn" data-inbox-action="'+(n.read_at?'unread':'read')+'">'+(n.read_at?'标为未读':'标为已读')+'</button>'+
    '<button type="button" class="btn" data-inbox-action="'+(n.archived_at?'restore':'archive')+'">'+(n.archived_at?'移回收件箱':'归档')+'</button></div>';
}
async function selectNotification(id){
  INBOX.selected=id;
  const n=INBOX.items.find(item=>item.id===id);
  if(!n)return;
  renderInboxList();renderInboxDetail(n);
  if(!n.read_at){
    try{await apiRaw("/api/inbox/"+encodeURIComponent(id),{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({action:"read"})});await loadInbox();}
    catch(e){companionToast("已读状态未保存："+e.message);}
  }
}
async function loadVoiceJobs(){
  if(voiceJobsLoading)return;
  voiceJobsLoading=true;
  try{
    const data=await api("/api/voice/jobs"),items=data.items||[];
    const signature=JSON.stringify(items.map(({updated,...rest})=>rest));
    if(signature===voiceJobsSignature)return;
    if([...document.querySelectorAll("#voiceJobs audio")].some(a=>!a.paused))return;
    voiceJobsSignature=signature;
    const states={pending:"合成中",done:"已完成",failed:"失败",cancelled:"已取消"};
    document.getElementById("voiceJobs").innerHTML=items.length?items.map(j=>'<article class="voice-model-card" style="margin-top:12px"><b>'+esc(j.text||j.id)+'</b><small>'+esc(j.queued?"排队中":j.stage||states[j.state]||j.state)+' · '+esc(new Date((j.created||j.updated||0)*1000).toLocaleString())+'</small>'+(j.error?'<p class="hint warn">'+esc(j.error)+'</p>':'')+(j.has_audio?'<audio controls preload="none" src="/api/voice/jobs/'+encodeURIComponent(j.id)+'/audio" aria-label="播放合成结果"></audio>':'')+(j.state==="pending"?'<button type="button" class="btn" data-voice-job="'+esc(j.id)+'" data-job-action="cancel">取消合成</button>':j.retryable&&["failed","cancelled"].includes(j.state)?'<button type="button" class="btn" data-voice-job="'+esc(j.id)+'" data-job-action="retry">重新合成</button>':'')+'</article>').join(""):'<div class="inbox-empty">还没有合成任务。你可以在聊天中让桌宠朗读或唱歌。</div>';
  }finally{voiceJobsLoading=false;}
}
async function loadVoiceProfiles(){
  const data=await api("/api/voice/profiles");
  voiceProfiles=data.items||[];
  renderVoiceProfiles();
}
function renderVoiceProfiles(){
  const selected=SETTINGS.draft.current_voice??SETTINGS.values.current_voice;
  document.getElementById("voiceModelCards").innerHTML=voiceProfiles.map(v=>'<article class="voice-model-card"><b>'+esc(v.name)+'</b><small>'+esc(v.engine||"当前引擎")+'</small><button type="button" class="btn" data-voice-profile="'+esc(v.name)+'"'+(selected===v.name?' disabled':'')+'>'+(selected===v.name?'已选择':'选择音色')+'</button><button type="button" class="btn" data-voice-preview="'+esc(v.name)+'">试听</button></article>').join("");
}
function initCompanion(){
  initMail();
  document.addEventListener("input",e=>captureSettingsDraft(e.target));
  document.addEventListener("change",e=>{
    captureSettingsDraft(e.target);
    if(e.target.dataset.set==="tts_engine"){
      renderSettings();
    }
  });
  document.getElementById("voiceSettingsSave").onclick=()=>saveSettings("voice");
  document.getElementById("modelSettingsSave").onclick=()=>saveSettings("model");
  document.getElementById("uiSettingsSave").onclick=()=>saveSettings("interface");
  document.getElementById("voicePreviewButton").onclick=e=>companionAction("preview_voice",{text:document.getElementById("voicePreviewText").value},e.target);
  document.getElementById("petSettingsTabs").addEventListener("click",e=>{
    const button=e.target.closest("[data-pet-pane]");if(!button)return;
    document.querySelectorAll("[data-pet-pane]").forEach(b=>{b.classList.toggle("active",b===button);b.setAttribute("aria-selected",String(b===button));});
    document.querySelectorAll("[data-pet-section]").forEach(section=>section.hidden=section.dataset.petSection!==button.dataset.petPane);
  });
  document.getElementById("inboxStatus").onchange=e=>{INBOX.status=e.target.value;INBOX.offset=0;loadTab("inbox");};
  document.getElementById("inboxArchived").onchange=e=>{INBOX.archived=e.target.checked;INBOX.offset=0;loadTab("inbox");};
  document.getElementById("inboxRefresh").onclick=()=>loadTab("inbox");
  document.getElementById("inboxCategories").addEventListener("click",e=>{
    const b=e.target.closest("[data-category]");if(!b)return;
    INBOX.category=b.dataset.category;INBOX.offset=0;
    document.querySelectorAll("[data-category]").forEach(x=>{x.classList.toggle("active",x===b);x.setAttribute("aria-selected",String(x===b));});
    loadTab("inbox");
  });
  document.addEventListener("click",async e=>{
    const b=e.target.closest("button");if(!b)return;
    if(b.dataset.voiceProfile){
      SETTINGS.draft.current_voice=b.dataset.voiceProfile;
      const input=document.querySelector('[data-set="current_voice"]');if(input)input.value=b.dataset.voiceProfile;
      updateSettingsDirtyCount();renderVoiceProfiles();
    }
    if(b.dataset.voicePreview)await companionAction("preview_voice",{voice:b.dataset.voicePreview,text:document.getElementById("voicePreviewText").value},b);
    if(b.dataset.voiceJob){
      b.disabled=true;
      try{const result=await apiRaw("/api/voice/jobs/"+encodeURIComponent(b.dataset.voiceJob),{method:"POST",headers:{"content-type":"application/json"},body:JSON.stringify({action:b.dataset.jobAction})});companionToast(result.message||"已受理");await loadVoiceJobs();}
      catch(error){companionToast(error.message);b.disabled=false;}
    }
    if(b.dataset.companion){const result=await companionAction(b.dataset.companion,{},b);if(result&&b.dataset.companion==="checkin"){todaySignature="";await loadToday();}}
    if(b.dataset.runId){navigatePage("runs");selectRun(b.dataset.runId);}
    if(b.dataset.inboxId){INBOX.category="all";INBOX.status="all";INBOX.archived=false;INBOX.offset=0;INBOX.selected=b.dataset.inboxId;navigatePage("inbox");await loadInbox();await selectNotification(b.dataset.inboxId);}
    if(b.dataset.notification)await selectNotification(b.dataset.notification);
    if(b.dataset.openMail){INBOX.category="email";MAIL.folder=b.dataset.mailFolder;document.getElementById("mailFolder").value=MAIL.folder;navigatePage("inbox");await loadInbox();await openMail(b.dataset.openMail);}
    if(b.dataset.inboxPage){INBOX.offset=Math.max(0,INBOX.offset+Number(b.dataset.inboxPage)*30);loadTab("inbox");}
    if(b.dataset.inboxAction){
      b.disabled=true;
      try{await apiRaw("/api/inbox/"+encodeURIComponent(INBOX.selected),{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({action:b.dataset.inboxAction})});await loadInbox();}
      catch(error){companionToast("未能保存："+error.message);b.disabled=false;}
    }
  });
  document.addEventListener("keydown",e=>{
    if(!["ArrowLeft","ArrowRight","Home","End"].includes(e.key)||e.target.getAttribute("role")!=="tab")return;
    const bar=e.target.closest('[role="tablist"]');if(!bar)return;
    const buttons=[...bar.querySelectorAll('[role="tab"]')],i=buttons.indexOf(e.target);
    const next=e.key==="Home"?0:e.key==="End"?buttons.length-1:(i+(e.key==="ArrowRight"?1:-1)+buttons.length)%buttons.length;
    e.preventDefault();buttons[next].focus();buttons[next].click();
  });
  refreshUnread();
  window.addEventListener("beforeunload",e=>{if(Object.keys(SETTINGS.draft).length){e.preventDefault();e.returnValue="";}});
  document.addEventListener("play",e=>{if(e.target.tagName==="AUDIO")document.querySelectorAll("audio").forEach(a=>{if(a!==e.target)a.pause();});},true);
}
