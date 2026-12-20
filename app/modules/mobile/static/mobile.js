"use strict";
const $ = id=>document.getElementById(id);
const labels = {basic:"日常工具",mail:"邮件",memory:"长期记忆",desktop:"桌面操作",notes:"手机便签",sync:"电脑对话同步",voice:"语音输入",mirror:"角色同步"};
const states = {running:"进行中",cancelled:"已停止",interrupted:"运行中断，结果待核对",provider_error:"模型连接失败",
  unknown:"结果待核对",rejected:"已拒绝",blocked:"已拦截",error:"执行出错",failed:"执行失败",awaiting_confirmation:"等待确认",
  chat:"已回复",completed:"已完成",ok:"已完成",success:"已完成",task_success:"已完成",task_failure:"执行失败",
  partial:"部分完成",blocked_by_policy:"已拦截",rejected_by_user:"已拒绝",failure:"未完成"};
const actions = {lookup_email:"核对联系人",search_mail:"查询邮件",send_email:"发送邮件",desktop_control:"操作电脑",
  open_app:"打开应用",feed_self:"投喂",read_text_file:"读取便签",create_file:"新建便签",remember_fact:"新增长期记忆",
  system_info:"电脑状态",calculate:"计算",get_weather:"天气",list_reminders:"查询提醒",add_reminder:"添加提醒",
  play_animation:"播放动作",get_pet_status:"桌宠状态",get_current_time:"时间",recall_memory:"查找记忆"};
let me, active, stream, ticket, draftRequest, lastEvent, recording, notifying = false, refreshBusy = false, submitting = false;
let reconnectTimer, portraitTimer, frameURL, portraitRequest, lastJobs, revision, refreshPending = false;
let pairing=false, pairAttempt, pairEpoch=0, pairProblem="", pending=false;
let jobs=[], desktopMessages=[], historyVersion, localVersion, shared=false;
let syncError="", latestRun;
// 手机扫码可能复用同一标签页，只更新片段而不重新加载脚本。
function readPairLink(){
  if(!location.hash) return;
  const key=new URLSearchParams(location.hash.slice(1)).get("pair");
  window.history.replaceState(null,"","/");
  if(!key || me || pairing) return;
  $("key").value=key;
  pairProblem="";
  pairHint("已填入配对码，请点「申请配对」。");
}
readPairLink();
addEventListener("hashchange",()=>{readPairLink();refresh();});
function randomId(){
  return Array.from(crypto.getRandomValues(new Uint8Array(16)),n=>n.toString(16).padStart(2,"0")).join("");
}

function notice(text=""){
  $("notice").textContent = text;
  $("notice").hidden = !text;
}
function el(tag,text,cls=""){
  const node = document.createElement(tag);
  node.className = cls;
  node.textContent = text;
  return node;
}
async function api(path, data, headers={}){
  const controller = new AbortController();
  const timer = setTimeout(()=>controller.abort(),path==="voice"?90000:path==="me"||path==="pair"?8000:15000);
  try {
    const r = await fetch("/api/"+path,{signal:controller.signal,cache:"no-store",...(data===undefined?{}:{
      method:"POST",headers:{"Content-Type":data instanceof ArrayBuffer?"application/octet-stream":"application/json","X-Pet-Mobile":"1",...headers},
      body:data instanceof ArrayBuffer?data:JSON.stringify(data)
    })});
    let value;
    try{value=await r.json();}
    catch(e){
      if(e.name!=="SyntaxError") throw e;
      throw Object.assign(new Error("电脑入口返回异常（HTTP "+r.status+"），请检查手机入口和私网转发。"),{connection:true});
    }
    if(!r.ok) throw Object.assign(new Error(value.detail||"请求失败（HTTP "+r.status+"）"),{status:r.status,code:value.code});
    return value;
  }catch(e){
    if(e.name!=="AbortError" && !(e instanceof TypeError)) throw e;
    const message=!navigator.onLine?"手机已离线，请恢复网络。":e.name==="AbortError"?
      "连接电脑超时，请检查两端的 Tailscale。":"无法连接电脑，请检查 Tailscale、私网转发和电脑的手机入口。";
    throw Object.assign(new Error(message),{connection:true});
  }finally{clearTimeout(timer);}
}
function pairHint(text,problem=false,retry=false){
  $("pairHint").textContent=text;
  $("pairHint").className=problem?"problem":"";
  $("retryPair").hidden=!retry;
}
function verify(code){
  pending=true;
  pairProblem="";
  pairAttempt=null;
  $("key").value="";
  $("pair").hidden=$("verify").hidden=false;
  $("pairForm").hidden=true;
  if(code) $("code").textContent=code;
  const missing=!$("code").textContent;
  pairHint(missing?"未找回核对数字，请在电脑重新生成配对码并扫码。":"申请已送达，请在两分钟内核对。",missing);
  notice();
}
function resetSession(){
  me = active = ticket = draftRequest = lastJobs = revision = null;
  jobs=[];
  desktopMessages=[];
  shared=false;
  localVersion=historyVersion=latestRun=null;
  syncError="";
  disconnect();
  stopVoice(true);
  $("mirror").checked=false;
  notifying=false;
  $("notify").textContent="开启本页任务通知";
  hidePortrait();
  if($("review").open) $("review").close();
  for(const id of ["messages","jobs","params","progress","code","accountName","stats","grants","name","operation"]) $(id).replaceChildren();
  $("draft").value = "";
  $("home").hidden = true;
  notice();
}
function error(e){
  if(e.status===401){
    if(me || pending){
      pairProblem=pending?"申请已失效或浏览器未保留凭据，请允许 Cookie 并重新扫码。":"授权已失效，请重新配对。";
      resetSession();
    }
    pending=false;
    $("pair").hidden=$("pairForm").hidden=false;
    $("verify").hidden=true;
    const ready=pairAttempt?"已连接电脑，请再次点「申请配对」。":"已连接电脑，可以申请配对。";
    pairHint(pairProblem||ready,!!pairProblem);
    return;
  }
  if(e.status===425) return verify(e.code);
  const reason=e.status||e.connection?e.message:"页面出错，请刷新后重试。";
  if(!me){
    $("pair").hidden=false;
    if(!e.connection || (pairing && navigator.onLine)) pairProblem=reason;
    pairHint(reason+(pairAttempt && e.connection?" 恢复后可再次申请。":""),true,true);
  }else {
    notice(reason);
    if(e.connection){
      $("online").textContent="正在重连";
      $("online").className="off";
    }
  }
}
$("pairForm").onsubmit = async e=>{
  e.preventDefault();
  if(pairing || me || pending) return;
  const key=$("key").value.trim(),name=$("device").value.trim();
  if(!key || !name || name.length>40){
    pairProblem=!key?"请填写配对码，或重新扫码。":"请填写设备名称，最长 40 字。";
    return pairHint(pairProblem,true);
  }
  pairing=true;
  pairEpoch++;
  pairProblem="";
  const button=$("pairSubmit");
  button.disabled=true;
  button.textContent="正在申请…";
  pairHint("正在联系电脑…");
  try {
    if(pairAttempt?.key!==key || pairAttempt.name!==name) pairAttempt={key,name,id:randomId()};
    const data=await api("pair",{key,name},{"X-Pet-Pair-Attempt":pairAttempt.id});
    verify(data.code);
  } catch(e){error(e);}
  finally{
    pairing=false;
    button.disabled=false;
    button.textContent="申请配对";
  }
};
$("retryPair").onclick=()=>{
  pairProblem="";
  pairHint("正在重新连接电脑…");
  refresh();
};

function display(info){
  me = info;
  const s = info.state, allows=k=>me.options.includes(k);
  $("home").hidden = false;
  $("pair").hidden = true;
  $("name").textContent = s.name;
  $("online").textContent = (allows("sync")?"双向同步":"在线")+" · Lv."+s.level+" · 心情 "+s.mood;
  $("online").className = "";
  $("accountName").textContent = me.device;
  $("stats").textContent = "体力 "+s.strength+"　饱食 "+s.satiety+"　心情 "+s.mood;
  $("grants").textContent = ["聊天与状态",...me.options.map(k=>labels[k])].join(" · ");
  $("mic").hidden = !allows("voice");
  $("history").textContent = allows("sync")?"双向同步已开启，聊天页显示最近 20 条电脑消息。":"在电脑的「手机连接」为本机开启「双向同步电脑聊天」，最近对话就会显示在聊天页。";
  $("mirrorOption").hidden = !allows("mirror");
  if (!allows("mirror")) { $("mirror").checked=false; hidePortrait(); }
  if (!allows("voice")) stopVoice(true);
  if(shared!==allows("sync")){
    shared=allows("sync");
    historyVersion=localVersion=latestRun=null;
    desktopMessages=[];
    renderThread(true);
  }
  controls();
}
function controls(){
  $("send").hidden = !!active;
  $("stop").hidden = !active;
  $("send").disabled = submitting||!!recording;
  $("mic").disabled = submitting||!!active||!!recording?.finishing;
}
function renderThread(changed=false){
  const thread=$("thread"), messages=$("messages");
  const pinned=thread.scrollHeight-thread.clientHeight-thread.scrollTop<90;
  const mirrored=new Set(desktopMessages.map(m=>m.run).filter(Boolean));
  const visible=shared ? jobs.filter(j=>!mirrored.has(j.run) && (
    j.status==="running" || j.publishing || (j.run===latestRun && (!j.answer || j.status==="cancelled"))
  )) : jobs;
  const version=JSON.stringify(visible.map(j=>[j.run,j.status]));
  if(!changed && localVersion===version) return;
  const prior=active;
  if(localVersion!==version){
    localVersion=version;
    const running=visible.find(j=>j.status==="running");
    if(prior?.run!==running?.run){
      disconnect();
      if(prior) notify();
      active=running?{run:running.run,seq:0,text:"",box:el("div","正在想…","bubble assistant")}:null;
      $("progress").textContent="";
    }
  }
  const rows=desktopMessages.map(m=>el("div",m.content,"bubble "+m.role));
  for(const j of visible){
    rows.push(el("div",j.question,"bubble user"));
    rows.push(j.run===active?.run ? active.box :
      el("div",clean(j.answer)||states[j.status]||"本轮没有正文","bubble assistant"));
  }
  if(!rows.length) rows.push(el("p","已经连上电脑，和我聊聊吧。","empty"));
  messages.replaceChildren(...rows);
  controls();
  if(pinned || (active && prior!==active)) scrollEnd();
}
async function syncThread(){
  if(!shared) return renderThread();
  let changed=false;
  try{
    const data=await api("history"+(historyVersion?"?since="+encodeURIComponent(historyVersion):""));
    if(!shared) return;
    if(data.messages){
      changed=!!data.revision || JSON.stringify(data.messages)!==JSON.stringify(desktopMessages);
      desktopMessages=data.messages;
      historyVersion=data.revision;
    }
    if(syncError && $("notice").textContent===syncError) notice();
    syncError="";
  }catch(e){
    if(e.status===403 || e.status===401){
      shared=false;
      desktopMessages=[];
      historyVersion=null;
      changed=true;
    }
    if(e.status!==503) throw e;
    syncError=e.message;
    notice(syncError);
  }finally{
    renderThread(changed);
  }
}
function scrollEnd(){
  $("thread").scrollTop = $("thread").scrollHeight;
}
function clean(text){
  return text.replace(/\s*\[(happy|happiness|sad|sadness|angry|anger|surprised|surprise|scared|confused|shy|proud|thinking|talking|love)\]\s*$/i,"");
}
function tasks(jobs){
  $("jobs").replaceChildren();
  if (!jobs.length) $("jobs").append(el("p","还没有手机任务。"));
  for (const j of [...jobs].reverse()){
    const row = el("article","");
    const when = new Date(j.created*1000).toLocaleString("zh-CN",{month:"short",day:"numeric",hour:"2-digit",minute:"2-digit"});
    row.append(el("small",when+" · "+(states[j.status]||j.status)),el("div",j.question));
    if (j.status==="running"){
      const btn = el("button","停止任务");
      btn.onclick = ()=>cancel(j.run);
      row.append(btn);
    } else if(j.answer) row.append(el("p",clean(j.answer)));
    $("jobs").append(row);
  }
}
const fields={app_name:"应用",sender:"发件人",recipient:"收件人",subject:"主题",body:"正文",reply_id:"原信编号",
  query:"检索词",contact:"联系人",offset:"起始位置",path:"文件位置",content:"内容",food_name:"食物",max_chars:"字数上限",
  category:"分类",kind:"类型",importance:"重要性",scope:"范围",supersedes:"替换编号",delay_minutes:"延时分钟",at_time:"提醒时间",
  steps:"操作顺序",window:"窗口",action:"操作",target:"目标",text:"文字",ocr:"文字识别",expect:"预期结果",send:"同时发送"};
const steps={observe:"识别界面",search:"搜索",wait:"等待出现",click:"点击",input:"填写空白输入框",
  focus:"切换到前台",pause_music:"暂停网易云音乐",close_music:"关闭网易云音乐主窗口"};
function describe(args,container){
  for(const [key,value] of Object.entries(args)){
    container.append(el("strong",fields[key]||key));
    if(key==="steps" && Array.isArray(value)){
      value.forEach((step,i)=>{
        const box=el("section","");
        box.append(el("b","第 "+(i+1)+" 步"));
        describe(step,box);
        container.append(box);
      });
    }else{
      const text=key==="action"?steps[value]||value:typeof value==="boolean"?(value?"是":"否"):value;
      container.append(el("div",String(text)));
    }
  }
}
function review(next){
  if (ticket?.id===next?.id) return;
  ticket = next;
  if (!ticket) { $("review").close(); $("params").replaceChildren(); return; }
  $("operation").textContent = actions[ticket.name]||ticket.name;
  $("params").replaceChildren();
  describe(JSON.parse(ticket.args),$("params"));
  $("params").scrollTop=0;
  if(!$("review").open) $("review").showModal();
}
async function decide(choice){
  const current=ticket;
  if(!current) return;
  $("allow").disabled = $("deny").disabled = true;
  try {
    await api("runs/"+current.run+"/decision",{ticket:current.id,choice});
    review(null);
    $("progress").textContent = choice==="approve"?"已确认，等待执行结果…":"已拒绝";
  } catch(e){error(e);}
  finally { $("allow").disabled = $("deny").disabled = false; refresh(); }
}
$("review").oncancel=e=>{e.preventDefault();decide("reject");};
$("allow").onclick=()=>decide("approve");
$("deny").onclick=()=>decide("reject");

function disconnect(){
  clearTimeout(reconnectTimer);
  stream?.close();
  stream=null;
}
function subscribe(){
  disconnect();
  if (!active||document.hidden) return;
  const task=active;
  lastEvent=Date.now();
  const source=stream=new EventSource("/api/runs/"+task.run+"/stream?after_seq="+task.seq);
  source.onmessage=e=>{
    if (stream!==source) return;
    lastEvent=Date.now();
    const item=JSON.parse(e.data);
    if(item.type==="heartbeat") return;
    const seq=Number(e.lastEventId);
    if (seq<=task.seq && item.type!=="completed") return;
    task.seq=seq;
    if(item.type==="text"){
      const t=$("thread"), pinned=t.scrollHeight-t.clientHeight-t.scrollTop<90;
      task.text+=item.text;
      task.box.textContent=clean(task.text);
      $("progress").textContent="";
      if(pinned) scrollEnd();
    } else if(item.type==="completed"){
      task.box.textContent=clean(item.text)||states[item.status]||"本轮没有正文";
      const job=jobs.find(j=>j.run===task.run);
      if(job) Object.assign(job,{status:item.status,answer:item.text,publishing:shared});
      revision=null;
      $("progress").textContent="";
      disconnect();
      active=null;
      controls();
      notify();
      refresh();
    } else if(item.type==="confirmation") {
      $("progress").textContent="等待你的确认";
      refresh();
    } else if(item.type==="tool"){
      $("progress").textContent=(actions[item.name]||item.name||"处理任务")+" · "+(states[item.status]||"处理中");
    }
  };
  source.onerror=()=>{
    if(stream!==source) return;
    disconnect();
    $("progress").textContent="连接恢复后继续读取…";
    reconnectTimer=setTimeout(refresh,1600);
  };
}
async function refresh(){
  if (document.hidden || pairing) return;
  if (refreshBusy) {refreshPending=true;return;}
  const epoch=pairEpoch;
  refreshBusy=true;
  try{
    const info=await api("me");
    if(epoch!==pairEpoch) return;
    pending=false;
    pairAttempt=null;
    $("code").textContent=$("key").value="";
    const recovered = !me||$("online").className==="off";
    display(info);
    if(recovered) notice();
    if(info.revision!==revision){
      const data=await api("runs");
      jobs=data.jobs;
      revision=data.revision;
      review(data.reviews[0]);
      const version=JSON.stringify(jobs.map(j=>[j.run,j.status]));
      if(version!==lastJobs){
        lastJobs=version;
        tasks(jobs);
      }
    }
    // 电脑可以单独发消息，手机任务版本不变时仍需核对桌面对话。
    await syncThread();
    if (active && (!stream||Date.now()-lastEvent>35000)) subscribe();
  } catch(e){if(epoch===pairEpoch) error(e);}
  finally {
    refreshBusy=false;
    if(refreshPending){refreshPending=false;queueMicrotask(refresh);}
  }
}
$("composer").onsubmit=async e=>{
  e.preventDefault();
  const text=$("draft").value.trim();
  if(!text||active||submitting||recording) return;
  submitting=true; controls();
  try{
    if(draftRequest?.text!==text) draftRequest={text,request_id:randomId()};
    const submitted=await api("runs",draftRequest);
    latestRun=submitted.run_id;
    draftRequest=null;
    if($("draft").value.trim()===text) $("draft").value="";
    $("draft").style.height="";
    $("progress").textContent="";
    notice();
    await refresh();
  } catch(e){error(e); if(!e.status) notice("提交结果待核对。请先查看任务，再重试原消息。");}
  finally{submitting=false;controls();}
};
$("draft").oninput=e=>{e.target.style.height="auto";e.target.style.height=e.target.scrollHeight+"px";};
$("draft").onkeydown=e=>{
  if (e.key==="Enter"&&!e.shiftKey&&!e.isComposing){e.preventDefault();$("composer").requestSubmit();}
};
async function cancel(run){
  try { await api("runs/"+run+"/cancel",{}); $("progress").textContent="已请求停止，等待结果…"; }
  catch(e){error(e);}
}
$("stop").onclick=()=>active&&cancel(active.run);
$("refresh").onclick=()=>{notice();refresh();};
for(const btn of document.querySelectorAll("[data-tab]")){
  btn.onclick=()=>{
    for(const tab of document.querySelectorAll("[data-tab]")){
      $(tab.dataset.tab).hidden=tab!==btn;
      if(tab===btn) tab.setAttribute("aria-current","page");
      else tab.removeAttribute("aria-current");
    }
    if(!$("chat").hidden) scrollEnd();
    portrait();
    refresh();
  };
}
function hidePortrait(){
  clearTimeout(portraitTimer);
  portraitRequest?.abort();
  portraitRequest=null;
  $("live").hidden=true;
  $("live").removeAttribute("src");
  if(frameURL) URL.revokeObjectURL(frameURL);
  frameURL=null;
}
function showFrame(bytes){
  const next=URL.createObjectURL(new Blob([bytes],{type:bytes[0]===82?"image/webp":"image/png"}));
  $("live").src=next;
  $("live").hidden=false;
  if(frameURL) URL.revokeObjectURL(frameURL);
  frameURL=next;
}
async function readFrames(reader,request,keepAlive){
  let pending=new Uint8Array(0);
  try{
    while(!request.signal.aborted){
      const {done,value}=await reader.read();
      if(done||request.signal.aborted) return;
      const chunk=new Uint8Array(pending.length+value.length);
      chunk.set(pending);
      chunk.set(value,pending.length);
      const view=new DataView(chunk.buffer);
      let offset=0, latest;
      // 代理可能拆开长度字段，也可能合并多帧。一次只展示最后一张完整画面。
      while(chunk.length-offset>=4){
        const length=view.getUint32(offset);
        if(!length||length>512*1024) throw Error();
        if(chunk.length-offset<length+4) break;
        latest=chunk.subarray(offset+4,offset+4+length);
        offset+=4+length;
      }
      pending=chunk.slice(offset);
      if(latest){
        keepAlive();
        showFrame(latest);
      }
    }
  }finally{reader.releaseLock();}
}
async function portrait(single=false){
  clearTimeout(portraitTimer);
  if(!$("mirror").checked||$("chat").hidden||document.hidden||!me?.options.includes("mirror")) return hidePortrait();
  if(portraitRequest) return;
  const request=portraitRequest=new AbortController();
  const save=navigator.connection?.saveData;
  const streaming=single!==true&&!save&&typeof ReadableStream!=="undefined";
  let timer;
  function keepAlive(){
    clearTimeout(timer);
    timer=setTimeout(()=>request.abort(),6000);
  }
  keepAlive();
  try{
    const r=await fetch(streaming?"/api/portrait/stream":"/api/portrait",{cache:"no-store",signal:request.signal});
    if(portraitRequest!==request) return;
    if([401,403,409].includes(r.status)){
      hidePortrait();
      $("mirror").checked=false;
      notice(r.status===409?"请先在电脑显示 Live2D 桌宠。":"角色同步授权已失效。");
      return;
    }
    if(!r.ok) throw Error();
    if(streaming){
      await readFrames(r.body.getReader(),request,keepAlive);
      if(portraitRequest===request) portraitTimer=setTimeout(()=>portrait(true),250);
    }else{
      const bytes=new Uint8Array(await r.arrayBuffer());
      if(portraitRequest!==request || request.signal.aborted) return;
      showFrame(bytes);
      portraitTimer=setTimeout(()=>portrait(true),save?1500:160);
    }
  }catch{
    if(portraitRequest===request) portraitTimer=setTimeout(()=>portrait(streaming),streaming?200:1500);
  }finally{
    clearTimeout(timer);
    request.abort();
    if(portraitRequest===request) portraitRequest=null;
  }
}
$("mirror").onchange=()=>portrait();
function stopVoice(discard=false){
  if (!recording) return;
  recording.discard=discard;
  recording.finishing=true;
  if(recording.recorder?.state==="recording") recording.recorder.stop();
  recording.input?.getTracks().forEach(t=>t.stop());
}
$("mic").onclick=async()=>{
  if(recording){stopVoice();return;}
  const session=recording={};
  controls();
  try{
    const context=new AudioContext();
    session.context=context;
    const input=session.input=await navigator.mediaDevices.getUserMedia({audio:true});
    if(document.hidden||session.discard){stopVoice(true);throw Error();}
    const chunks=[],recorder=session.recorder=new MediaRecorder(input);
    recorder.ondataavailable=e=>chunks.push(e.data);
    recorder.onstop=async()=>{
      clearTimeout(session.timer);
      input.getTracks().forEach(t=>t.stop());
      $("mic").disabled=true;
      $("mic").textContent="识别中";
      try{
        if(session.discard) return;
        const src=await context.decodeAudioData(await new Blob(chunks).arrayBuffer());
        const offline=new OfflineAudioContext(1,Math.min(480000,Math.ceil(src.duration*16000)),16000);
        const node=offline.createBufferSource();
        node.buffer=src;node.connect(offline.destination);node.start();
        const data=(await offline.startRendering()).getChannelData(0);
        const pcm=Int16Array.from(data,x=>Math.max(-1,Math.min(1,x))*32767);
        if(session.discard) return;
        const {text}=await api("voice",pcm.buffer);
        if(!session.discard && me){
          $("draft").value+=text;
          $("draft").dispatchEvent(new Event("input"));
          notice(text?"":"没听清，请重试。");
        }
      }catch(e){if(e.status) error(e);else notice("语音识别失败，请重试。");}
      finally{context.close();recording=null;$("mic").textContent="语音";controls();}
    };
    recorder.start();
    session.timer=setTimeout(()=>stopVoice(),29000);
    $("mic").textContent="结束";
    notice("正在录音，点结束后转成草稿。");
  }catch{
    session.input?.getTracks().forEach(t=>t.stop());session.context?.close();
    recording=null;controls();notice("无法录音，请检查浏览器的麦克风权限。");
  }
};
$("notify").onclick=async()=>{
  if(!("Notification" in window)||!("serviceWorker" in navigator)) return notice("此浏览器不支持通知，请尝试添加到主屏幕。");
  notifying=!notifying&&await Notification.requestPermission()==="granted";
  $("notify").textContent=notifying?"关闭本页任务通知":"开启本页任务通知";
  if(Notification.permission!=="granted") notice("通知未获授权。");
};
async function notify(){
  if(!notifying) return;
  try{await (await navigator.serviceWorker.ready).showNotification("随身桌宠",{body:"手机任务已结束，请打开查看。",tag:"pet-task"});}catch{notice("无法显示通知。");}
}
document.addEventListener("visibilitychange",()=>{
  if(document.hidden){disconnect();hidePortrait();stopVoice(true);}
  else{refresh();portrait();}
});
addEventListener("online",refresh);
addEventListener("pagehide",hidePortrait);
addEventListener("pageshow",()=>{refresh();portrait();});
setInterval(refresh,2500);
if("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(()=>notice("暂时无法缓存页面。"));
refresh();
