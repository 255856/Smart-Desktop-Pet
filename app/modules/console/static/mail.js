const MAIL={account:null,folder:"inbox",search:"",offset:0,selected:null,detail:null,revision:0,busy:false,signature:"",requestId:null,replyId:"",sending:false,uncertain:false,draftDirty:false,poll:null};
async function mailRequest(path,body){
  const response=await fetch("/api/mail/"+path,{method:"POST",headers:{"content-type":"application/json"},body:JSON.stringify(body||{})});
  const result=await response.json();
  if(!response.ok){const error=new Error(result.detail||"邮箱请求失败");error.status=response.status;throw error;}
  return result;
}
function mailNotice(message,target="mailStatus"){
  const el=document.getElementById(target);
  // 落点元素缺失说明 id 改名了：出声比静默吞掉好排查
  if(!el){console.warn("mailNotice: 落点元素不存在",target);return;}
  el.textContent=message;
  // 错误态只属于顶栏这个全局状态位；账号面板和发件结果各有各的落点，不跟着染色。
  if(target==="mailStatus")el.classList.toggle("warn",!!message);
}
function mailErrorText(error,subject){
  const raw=String((error&&error.message)||"");
  // 公共 api() 抛的是「路径 + 状态码」，对用户等于没解释：换成中文，状态码留着
  const apiFail=raw.match(/^\/api\/\S*\s(\d{3})$/);
  const status=(error&&error.status)?Number(error.status):0;
  // 服务端原文可能是英文（Internal Server Error），直接甩给用户等于没解释：
  // 只有中文原文留给用户看，英文的一律换成状态码 + 中文兜底
  const detail=/[\u4e00-\u9fff]/.test(raw)?raw:"";
  if(apiFail)return subject+"失败（HTTP "+apiFail[1]+"）。详情见服务端日志。";
  if(status)return subject+"失败（HTTP "+status+"）。"+(detail||"详情见服务端日志。");
  if(/failed to fetch|networkerror|load failed/i.test(raw))return subject+"失败：无法连接本机邮件服务，请确认邮件服务已启动。";
  return subject+"失败："+(detail||"原因未知，详情见服务端日志。");
}
function mailUuid(){return crypto.randomUUID?crypto.randomUUID():"xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g,c=>{const n=Math.floor(Math.random()*16);return(c==="x"?n:(n&3)|8).toString(16);});}
async function loadMail(){
  if(MAIL.busy){MAIL.reload=true;return;}
  const query=new URLSearchParams({folder:MAIL.folder,search:MAIL.search,offset:String(MAIL.offset)});
  const viewKey=query.toString();
  MAIL.busy=true;
  try{
    const [status,data]=await Promise.all([api("/api/mail/status"),api("/api/mail/messages?"+query)]);
    if(viewKey!==new URLSearchParams({folder:MAIL.folder,search:MAIL.search,offset:String(MAIL.offset)}).toString()){MAIL.reload=true;return;}
    MAIL.account=status.account;
    document.getElementById("mailShell").hidden=!status.configured;
    document.getElementById("mailAccountName").textContent=MAIL.account?MAIL.account.address:"还没有连接邮箱";
    const statusEl=document.getElementById("mailStatus");
    statusEl.textContent=status.error||(status.syncing?"正在同步…":status.last_sync?"最近同步 "+new Date(status.last_sync*1000).toLocaleTimeString():"尚未同步");
    statusEl.classList.toggle("warn",!!status.error);
    ["mailSync","mailCompose","mailTest","mailDisconnect"].forEach(id=>document.getElementById(id).disabled=!status.configured);
    if(!status.configured){document.getElementById("mailAccountPanel").hidden=false;document.getElementById("mailAccountToggle").setAttribute("aria-expanded","true");document.getElementById("mailList").innerHTML='<div class="inbox-empty">尚未连接邮箱</div>';return;}
    if(MAIL.offset&&MAIL.offset>=data.total){MAIL.offset=0;MAIL.signature="";setTimeout(loadMail,0);return;}
    const signature=JSON.stringify([query.toString(),MAIL.selected,data]);
    if(signature===MAIL.signature)return;
    MAIL.signature=signature;
    document.getElementById("mailList").innerHTML=data.items.length?data.items.map(m=>'<button type="button" class="inbox-row'+(m.id===MAIL.selected?' active':'')+'" data-mail-id="'+esc(m.id)+'"><b>'+(!m.read_at&&MAIL.folder==="inbox"?'<span class="inbox-unread" aria-label="未读"></span>':'')+esc(m.subject)+'</b><p>'+esc(m.sender)+'</p><small>'+esc(MAIL.folder==="outbox"?mailState(m.state):mailDate(m))+'</small></button>').join(""):'<div class="inbox-empty">'+(status.syncing?'正在同步邮件…':'没有符合条件的邮件。')+'</div>';
    document.getElementById("mailPager").innerHTML=data.total>30?'<div class="pager"><span>'+ (MAIL.offset+1)+'–'+Math.min(MAIL.offset+30,data.total)+' / '+data.total+'</span><button class="btn" data-mail-page="-1"'+(!MAIL.offset?' disabled':'')+'>上一页</button><button class="btn" data-mail-page="1"'+(MAIL.offset+30>=data.total?' disabled':'')+'>下一页</button></div>':'';
  }catch(e){mailNotice(mailErrorText(e,"邮件加载"));}
  finally{MAIL.busy=false;if(MAIL.reload){MAIL.reload=false;setTimeout(loadMail,0);}}
}
function mailState(state){return {sending:"正在发送",sent:"服务器已接收",failed:"发送失败",unknown:"发送结果待核对"}[state]||state;}
function mailDate(item){
  if(item.date)return String(item.date);
  const timestamp=Number(item.created);
  if(!Number.isFinite(timestamp)||timestamp<=0)return "未提供时间";
  const date=new Date(timestamp*1000);
  return Number.isNaN(date.getTime())?"未提供时间":date.toLocaleString();
}
function mailBody(message,loadExternal=false){
  if(!message.body_html)return '<div class="mail-body">'+esc(message.body||"（邮件没有正文）")+'</div>';
  const body=document.createElement("template");body.innerHTML=message.body_html;
  const remote=[...body.content.querySelectorAll("img[data-remote-src]")];
  if(loadExternal)remote.forEach(img=>{
    const source=img.getAttribute("data-remote-src");
    if(!/^https?:\/\//i.test(source))return;
    if(!("credentialless" in document.createElement("iframe")))img.crossOrigin="anonymous";
    img.referrerPolicy="no-referrer";img.src=source;img.removeAttribute("data-remote-src");
  });
  const page=`<!doctype html><html><head><meta charset="utf-8"><meta name="referrer" content="no-referrer"><meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; img-src data:${loadExternal?" https: http:":""}; form-action 'none'; base-uri 'none'"><style>html{color-scheme:light}body{margin:16px;color:#292933;background:#fff;font:15px/1.7 Arial,sans-serif;overflow-wrap:anywhere}table{max-width:100%}pre{white-space:pre-wrap}img{max-width:100%}</style></head><body>${body.innerHTML}</body></html>`;
  const notice=remote.length&&!loadExternal?'<p class="hint">此邮件包含 '+remote.length+' 张外部图片，加载可能让发件方获知你已打开邮件。<button type="button" class="btn" id="mailLoadImages">加载本封邮件的图片</button></p>':"";
  return notice+'<iframe class="mail-html-body" title="邮件正文" sandbox="" credentialless referrerpolicy="no-referrer" srcdoc="'+esc(page)+'"></iframe>';
}
async function openMail(id){
  const revision=++MAIL.revision,folder=MAIL.folder;MAIL.selected=id;
  document.querySelectorAll("[data-mail-id]").forEach(b=>b.classList.toggle("active",b.dataset.mailId===id));
  const detail=document.getElementById("mailDetail");detail.innerHTML='<div class="inbox-empty">正在读取邮件…</div>';
  let readNotice="";
  try{
    const m=await api("/api/mail/"+(folder==="outbox"?"outbox/":"messages/")+encodeURIComponent(id));
    if(revision!==MAIL.revision)return;
    MAIL.detail=m;
    detail.innerHTML='<h2>'+esc(m.subject)+'</h2><div class="inbox-meta">'+esc(m.sender||m.recipient)+'<br>'+esc(mailDate(m))+'</div>'+(folder==="outbox"?'<p>'+esc(mailState(m.state))+'</p><p class="hint warn">'+esc(m.error||"")+'</p>':'')+mailBody(m)+(m.attachments&&m.attachments.length?'<div class="mail-attachments">'+m.attachments.map(a=>'<a download href="/api/mail/messages/'+encodeURIComponent(id)+'/attachments/'+a.index+'">'+esc(a.name)+' · '+Math.ceil(a.size/1024)+' KB</a>').join("")+'</div>':'')+(folder==="inbox"?'<div class="today-actions"><button type="button" class="btn primary" id="mailReply">回复邮件</button></div>':'')+(folder==="outbox"&&m.state==="failed"?'<button type="button" class="btn" id="mailEditFailed">编辑后重新发送</button>':'');
    const loadImages=document.getElementById("mailLoadImages");
    if(loadImages)loadImages.onclick=()=>{
      if(revision!==MAIL.revision)return;
      const frame=detail.querySelector(".mail-html-body");
      frame.outerHTML=mailBody(m,true);
      loadImages.parentElement.remove();
    };
    if(folder==="inbox"){
      document.getElementById("mailReply").onclick=()=>startMailDraft(m);
      try{await mailRequest("messages/"+encodeURIComponent(id)+"/read");}
      catch(e){readNotice="正文已打开，但已读状态未保存："+mailErrorText(e,"标记已读");}
    }else if(m.state==="failed")document.getElementById("mailEditFailed").onclick=()=>startMailDraft(null,m);
    MAIL.signature="";await loadMail();
  }catch(e){if(revision===MAIL.revision)detail.innerHTML='<div class="inbox-empty">'+esc(mailErrorText(e,"读取邮件"))+'<button class="btn" type="button" id="mailReadRetry">重试</button></div>';const retry=document.getElementById("mailReadRetry");if(retry)retry.onclick=()=>openMail(id);}
  finally{
    // 这条提示要写在同步状态之后：写在前面会被 loadMail 的状态行立刻覆盖；
    // 放在 finally 里是怕外层 catch（详情区报错）把提示吞掉 —— 外层失败时
    // 详情区报取信失败、顶栏报已读没保存，两件事都要让用户知道
    const statusEl=document.getElementById("mailStatus");
    if(readNotice&&statusEl&&!statusEl.classList.contains("warn"))mailNotice(readNotice);
  }
}
function mailboxAddress(value){const match=(value||"").match(/<([^<>]+)>/);return(match?match[1]:value||"").trim();}
function startMailDraft(reply=null,failed=null){
  if(MAIL.sending){mailNotice("当前邮件仍在发送，请在发件记录中查看状态","mailSendResult");return;}
  if(MAIL.uncertain&&!confirm("上一封邮件的发送结果不确定。请先核对邮箱网页中的已发送邮件，确认后另写一封？"))return;
  if(!MAIL.uncertain&&MAIL.draftDirty&&!confirm("放弃当前尚未发送的草稿，改写这封邮件？"))return;
  const form=document.getElementById("mailComposeForm");form.reset();
  MAIL.requestId=mailUuid();MAIL.replyId=reply?reply.id:"";MAIL.draftDirty=false;MAIL.uncertain=false;
  form.elements.recipient.value=failed?failed.recipient:reply?mailboxAddress(reply.reply_to||reply.sender):"";
  form.elements.subject.value=failed?failed.subject:reply?(/^re:/i.test(reply.subject)?reply.subject:"Re: "+reply.subject):"";
  form.elements.body.value=failed?failed.body:reply?"\n\n—— 原邮件 ——\n"+reply.sender+"\n"+reply.body.split("\n").map(line=>"> "+line).join("\n"):"";
  MAIL.replyId=failed?failed.reply_id:MAIL.replyId;
  MAIL.draftDirty=!!(reply||failed);
  document.getElementById("mailSend").disabled=false;
  document.getElementById("mailComposeTitle").textContent=reply?"回复邮件":"写信";
  document.getElementById("mailComposePanel").hidden=false;
  mailNotice("","mailSendResult");form.elements[reply?"body":"recipient"].focus();
}
async function pollMailSend(id){
  clearTimeout(MAIL.poll);
  try{
    const item=await api("/api/mail/outbox/"+encodeURIComponent(id));
    mailNotice(mailState(item.state)+(item.error?"："+item.error:""),"mailSendResult");
    if(item.state==="sending"){MAIL.poll=setTimeout(()=>pollMailSend(id),2000);return;}
    MAIL.sending=false;
    MAIL.uncertain=item.state==="unknown";
    document.getElementById("mailSend").disabled=MAIL.uncertain;
    if(item.state==="sent"){
      const form=document.getElementById("mailComposeForm");
      const unchanged=JSON.stringify(Object.fromEntries(new FormData(form)))===MAIL.sentDraft;
      if(unchanged){MAIL.draftDirty=false;MAIL.replyId="";form.reset();}
      MAIL.requestId=mailUuid();
      mailNotice("邮件服务器已接收。可在发件记录查看；这不代表收件人已经阅读。","mailSendResult");
    }else if(item.state==="failed"){MAIL.requestId=mailUuid();}
    await loadMail();
  }catch(e){mailNotice("暂时无法确认发送结果。请在发件记录核对，勿重复发送。","mailSendResult");MAIL.poll=setTimeout(()=>pollMailSend(id),5000);}
}
function initMail(){
  const accountForm=document.getElementById("mailAccountForm"),compose=document.getElementById("mailComposeForm");
  document.getElementById("mailAccountToggle").onclick=e=>{
    const panel=document.getElementById("mailAccountPanel");panel.hidden=!panel.hidden;e.currentTarget.setAttribute("aria-expanded",String(!panel.hidden));
    if(!panel.hidden&&MAIL.account){Object.entries(MAIL.account).forEach(([k,v])=>{if(accountForm.elements[k])accountForm.elements[k].value=v;});document.getElementById("mailCustom").hidden=MAIL.account.provider!=="custom";}
  };
  document.getElementById("mailProvider").onchange=e=>document.getElementById("mailCustom").hidden=e.target.value!=="custom";
  accountForm.onsubmit=async e=>{
    e.preventDefault();
    if(MAIL.sending)return mailNotice("当前邮件仍在发送，请稍后修改账户","mailAccountResult");
    if(MAIL.draftDirty&&!confirm("保存连接前放弃当前写信草稿？如正在更换邮箱，本机邮件缓存和发件记录也会清除。"))return;
    const fields=Object.fromEntries(new FormData(accountForm));
    if(MAIL.account&&!MAIL.draftDirty&&!confirm("保存邮箱设置？更换账户或服务器会清除本机邮件缓存和发件记录。"))return;
    const button=e.submitter||accountForm.querySelector('[type="submit"]');button.disabled=true;
    try{const data=await mailRequest("account",fields);MAIL.account=data.account;MAIL.selected=null;MAIL.detail=null;MAIL.revision++;MAIL.signature="";MAIL.draftDirty=false;MAIL.uncertain=false;MAIL.requestId=null;MAIL.replyId="";compose.reset();document.getElementById("mailComposePanel").hidden=true;document.getElementById("mailDetail").textContent="选择一封邮件查看详情";accountForm.elements.password.value="";mailNotice("连接已保存。可先测试登录，再同步邮件。","mailAccountResult");await loadMail();}catch(error){mailNotice(mailErrorText(error,"保存邮箱设置"),"mailAccountResult");}finally{button.disabled=false;}
  };
  document.getElementById("mailTest").onclick=async e=>{e.target.disabled=true;mailNotice("正在测试收件与发信登录…","mailAccountResult");try{mailNotice((await mailRequest("test")).message,"mailAccountResult");}catch(error){mailNotice(mailErrorText(error,"测试收发登录"),"mailAccountResult");}finally{e.target.disabled=false;}};
  document.getElementById("mailSync").onclick=async e=>{e.target.disabled=true;try{await mailRequest("sync");MAIL.signature="";await loadMail();}catch(error){mailNotice(mailErrorText(error,"邮件同步"));}finally{e.target.disabled=false;}};
  document.getElementById("mailDisconnect").onclick=async()=>{
    if(MAIL.sending)return mailNotice("请等待发信结束后再断开","mailAccountResult");
    if(!confirm("断开邮箱并清除本机缓存、授权码和发件记录？服务器上的邮件会保留。"))return;
    try{await mailRequest("disconnect");MAIL.signature="";MAIL.selected=null;MAIL.detail=null;MAIL.revision++;MAIL.draftDirty=false;MAIL.uncertain=false;MAIL.requestId=null;MAIL.replyId="";compose.reset();document.getElementById("mailComposePanel").hidden=true;accountForm.reset();document.getElementById("mailCustom").hidden=true;document.getElementById("mailPager").textContent="";document.getElementById("mailDetail").textContent="邮箱已断开";await loadMail();}catch(e){mailNotice(mailErrorText(e,"断开邮箱"),"mailAccountResult");}
  };
  document.getElementById("mailFolder").onchange=e=>{MAIL.folder=e.target.value;MAIL.offset=0;MAIL.selected=null;MAIL.revision++;document.getElementById("mailDetail").textContent="选择一封邮件查看详情";loadMail();};
  let searchTimer;document.getElementById("mailSearch").oninput=e=>{clearTimeout(searchTimer);searchTimer=setTimeout(()=>{MAIL.search=e.target.value;MAIL.offset=0;loadMail();},250);};
  document.getElementById("mailCompose").onclick=()=>{if(MAIL.draftDirty&&!MAIL.uncertain){document.getElementById("mailComposePanel").hidden=false;compose.elements.body.focus();}else startMailDraft();};
  document.getElementById("mailComposeClose").onclick=()=>document.getElementById("mailComposePanel").hidden=true;
  compose.oninput=()=>{MAIL.draftDirty=true;};
  document.getElementById("mailDraftClear").onclick=()=>{if(MAIL.sending)return;if(MAIL.draftDirty&&!confirm(MAIL.uncertain?"发送结果不确定，放弃草稿不会撤回邮件。请核对已发送邮件后再继续。确认放弃？":"放弃尚未发送的草稿？"))return;compose.reset();MAIL.draftDirty=false;MAIL.uncertain=false;MAIL.requestId=null;MAIL.replyId="";document.getElementById("mailSend").disabled=false;document.getElementById("mailComposePanel").hidden=true;};
  compose.onsubmit=async e=>{
    e.preventDefault();if(MAIL.sending||MAIL.uncertain)return;
    const fields=Object.fromEntries(new FormData(compose));
    if(!confirm("发送给："+fields.recipient+"\n主题："+fields.subject+"\n\n确认发送这封邮件？"))return;
    MAIL.sending=true;document.getElementById("mailSend").disabled=true;
    MAIL.sentDraft=JSON.stringify(fields);
    MAIL.requestId=MAIL.requestId||mailUuid();
    try{const result=await mailRequest("send",{...fields,request_id:MAIL.requestId,reply_id:MAIL.replyId});await pollMailSend(result.id);}
    catch(error){MAIL.sending=false;MAIL.uncertain=!error.status||error.status>=500;mailNotice(mailErrorText(error,"邮件发送")+(MAIL.uncertain?"请求结果不确定，请先核对发件记录和邮箱网页中的已发送邮件。草稿已保留。":"草稿已保留，可修改后重试。"),"mailSendResult");document.getElementById("mailSend").disabled=MAIL.uncertain;}
  };
  document.getElementById("mailList").onclick=e=>{const row=e.target.closest('[data-mail-id]');if(row)openMail(row.dataset.mailId);};
  document.getElementById("mailPager").onclick=e=>{const b=e.target.closest('[data-mail-page]');if(b){MAIL.offset=Math.max(0,MAIL.offset+Number(b.dataset.mailPage)*30);loadMail();}};
  window.addEventListener("beforeunload",e=>{if(MAIL.draftDirty||MAIL.sending){e.preventDefault();e.returnValue="";}});
}
