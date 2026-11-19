const INBOX={category:"all",status:"all",archived:false,offset:0,selected:null,items:[],total:0,revision:0,signature:""};
let todayRequest=null;
let companionToastTimer;
let voiceProfiles=[];
let voiceJobsLoading=false;
let voiceJobsSignature="";
let voiceJobItems=[];
//: 合成任务一页 8 条 —— 任务卡带音频控件，一页太多滚动起来会迷路。
const VOICE_JOB_PAGE=8;
const PAGE_TITLES={today:"今天，也一起慢慢来。",settings:"把喜欢的样子，留下来。",inbox:"每一条消息，都有去处。",memory:"一点一点，记得更清楚。",voice:"让声音，也有熟悉的温度。",cost:"知道花在哪里，用起来更安心。",runs:"聊过的事，都能回头看看。",tools:"她能做什么，你来决定。",decision:"每一次回应，都有来由。",state:"陪伴的日子，慢慢长大。",config:"连接好，剩下的交给陪伴。",health:"有问题，知道从哪里处理。"};
const SETTING_HINT={voice_service_enabled:"关闭后停止语音合成、试听与唱歌，也不会自动启动本地 GPT-SoVITS 模型",model_base_url:"支持兼容 OpenAI 的接口",model_api_key:"留空保留当前密钥",model_name:"填写服务提供的模型名称",tts_enabled:"在支持的回复场景中自动朗读",tts_engine:"选择实际使用的语音服务",current_voice:"也可以在上方音色卡片中选择",notification_quiet:"普通消息保留在收件箱，不弹出提示",reminder_sound:"到点事项播放提示音",reminder_speech:"到点事项同时读给你听"};
Object.assign(SETTING_HINT,{
  tts_engine:"服务分别保存地址和密钥；小米克隆使用现有参考音频，不启动本地模型",
  xiaomi_base_url:"官方：https://api.xiaomimimo.com/v1；兼容网关可填写自己的 /v1 地址",
  xiaomi_api_key:"小米语音专用密钥；留空保留，独立于聊天服务",
  xiaomi_model:"tts 为预置音色；voiceclone 复用参考音频；voicedesign 按音色描述生成",
  xiaomi_voice:"预置模型填写 mimo_default 等音色 ID；克隆与音色设计模型忽略此项",
  xiaomi_ref_audio:"克隆时上传此文件；留空使用当前音色卡片的参考音频（如大肥鱼）",
  xiaomi_auth:"小米官方使用 api-key；Tokenpapa 等网关通常使用 bearer，按服务文档选择",
  xiaomi_instruction:"控制语气、情绪和语速；克隆时额外指定年龄、声线或音高可能降低相似度。音色设计模型在这里描述目标声音",
  minimax_api_key:"语音专用密钥；留空保留。兼容从聊天配置读取的旧用法",
  openai_tts_base_url:"需支持 /audio/speech 且返回 WAV；普通聊天接口不能用于语音合成",
  openai_tts_instruction:"仅支持风格指令的模型需要；tts-1 等模型请留空",
});
const VOICE_ENGINE_LABEL={edge:"Edge 朗读",gptsovits:"本地 GPT-SoVITS",xiaomi:"小米 MiMo / 兼容网关",minimax:"MiniMax 语音",openai:"OpenAI 兼容语音 API"};
const SETTING_LABEL={tts_enabled:"自动朗读回复",tts_engine:"语音引擎",model_base_url:"服务地址"};
const TOOL_PRESENTATION={
  add_reminder:["添加提醒","安排一个时间，到点提醒你"],list_reminders:["查看提醒","看看接下来有哪些待办"],delete_reminder:["取消提醒","删除指定的待办提醒"],
  countdown:["开始倒计时","为一件小事计时"],list_countdowns:["查看倒计时","查看还在运行的计时"],cancel_countdown:["取消倒计时","停止指定的计时"],
  get_current_time:["查看时间","了解现在的日期与时间"],get_pet_status:["看看桌宠","查看饱食、心情和成长状态"],
  web_search:["搜索资料","在网上查找相关信息"],remember_fact:["记住一件事","保存你们聊过的事实与偏好"],recall_memory:["回想往事","从长期记忆里搜索相关点滴"],forget_memory:["忘记一件事","删除符合关键词的记忆"],
  system_info:["系统信息","查看电脑的运行情况"],open_app:["打开应用","启动你指定的本机应用"],open_website:["打开网址","在浏览器中打开一个页面"],
  list_desktop_files:["查看桌面文件","查找桌面上的文件"],open_file_explorer:["打开文件夹","在文件管理器中查看允许的位置"],
  mcp_fs_fs_read_file:["阅读文件","读取允许位置中的文本内容"],mcp_fs_fs_search_files:["搜索文件","在允许位置中按名称查找文件"],mcp_fs_fs_list_dir:["查看文件夹","列出允许位置中的文件"],
  mcp_voice_speak:["语音朗读","把一句话读出来"],mcp_voice_sing:["唱一小段","使用本地音色合成一段歌声"],mcp_voice_status:["声音服务状态","检查本机语音服务与音色"],
  browser:["浏览网页","打开页面并与网页内容交互"],query_slang:["查阅常用语","查看已经确认的表达习惯"],submit_slang:["收录常用语","提交一个待确认的表达习惯"],
  Task:["协作处理任务","把一项工作交给专门的助手"],calculate:["计算一下","安全计算数学表达式"],convert_units:["换算单位","换算长度、重量、温度与速度"],date_info:["查看日期","查询公历、农历与节日"],get_weather:["看看天气","了解指定城市的天气"],
  change_pet_emotion:["换个表情","切换桌宠的情绪表现"],clear_bubble:["收起气泡","清除桌宠头顶的文字"],feed_self:["吃点东西","让桌宠进食并恢复状态"],play_animation:["做个动作","播放桌宠已有的动作"],say_to_user:["说一句话","在桌宠气泡中显示消息"],send_sticker:["发个表情","在聊天中发送本地表情包"],
  clipboard_copy:["复制文本","把一段文字放到剪贴板"],get_clipboard:["读取剪贴板","读取当前复制的文本"],get_battery:["查看电量","了解电脑的电池状态"],get_brightness:["查看亮度","读取屏幕亮度"],set_brightness:["调整亮度","按你的要求调整屏幕亮度"],get_volume:["查看音量","读取系统音量"],set_volume:["调整音量","设置系统播放音量"],
  get_tts_mute_status:["查看朗读静音","了解朗读是否处于静音时间"],set_tts_mute_until:["暂时安静","在指定时间内暂停朗读"],unmute_tts:["恢复朗读","结束朗读静音状态"],
  fetch_url_text:["阅读网页","提取指定网页的文字"],read_file:["阅读文件","读取文档与其他支持格式的内容"],read_text_file:["阅读文本","读取允许位置中的文本文件"],create_file:["新建文件","在允许位置创建文本文件，保留已有文件"],edit_file:["编辑文件","修改本地文件中的文本"],multi_edit:["批量编辑","在文件中应用多项文本修改"],search_files:["查找文件","按名称搜索本地文件"],grep_files:["搜索文件内容","在文件正文中查找关键词"],glob_files:["按规则找文件","按路径模式匹配文件"],
  list_installed_apps:["查看已装应用","查找电脑上已经安装的程序"],list_processes:["查看运行程序","列出正在运行的进程"],kill_process:["结束进程","停止指定的运行程序"],lock_screen:["锁定屏幕","锁定当前 Windows 会话"],open_notepad:["打开记事本","打开记事本并填写指定文字"],open_terminal:["打开终端","启动命令行窗口"],run_script:["运行脚本","在现有权限范围内执行脚本"],
  ocr_image:["识别图片文字","从图片中提取文字内容"],understand_image:["看看图片","理解图片中的内容"],take_screenshot_tool:["截取屏幕","获取当前屏幕画面"],send_notification:["桌面提醒","在桌面显示系统通知"],set_wifi:["无线网络开关","按授权切换无线网络状态"],set_bluetooth:["蓝牙开关","按授权切换蓝牙状态"],
  generate_image:["生成图片","根据描述制作一张图片"],generate_video:["生成视频","按描述发起视频生成任务"],generate_audio:["生成音频","根据描述制作一段音频"],update_self:["更新陪伴资料","修改桌宠的身份、价值与行为资料"],use_skill:["使用技能","读取并应用已安装的技能"],
  mcp_aw_aw_get_recent_activities:["回看近期活动","了解最近使用的窗口与应用"],mcp_aw_aw_get_current_window:["查看当前窗口","读取当前活动窗口的信息"],mcp_aw_aw_get_browser_tabs:["回看浏览记录","读取活动感知服务记录的网页"],mcp_aw_aw_status:["活动感知状态","检查活动感知服务是否可用"]
};
let toolCategory="all";
function memoryKindLabel(kind){return ({fact:"事实",preference:"偏好",person:"人物",event:"经历",routine:"习惯"})[kind]||kind;}
function toolCategoryOf(tool){
  const name=tool.name||"";
  if(/voice|speak|sing|tts|audio/.test(name))return "voice";
  if(/file|directory|folder|desktop|document/.test(name))return "files";
  if(/system|process|volume|brightness|shutdown|restart|sleep|lock|power|app|window|clipboard|wifi|bluetooth|battery|terminal|script|screenshot|notification|mcp_aw/.test(name))return "system";
  return "daily";
}
function renderToolCatalog(inv){
  const keyword=(document.getElementById("toolSearch").value||"").trim().toLowerCase();
  const tools=((inv&&inv.tools)||[]).filter(t=>{
    const p=TOOL_PRESENTATION[t.name]||[TOOL_NAME[t.name]||t.name,""];
    return (toolCategory==="all"||toolCategoryOf(t)===toolCategory)&&(!keyword||[t.name,...p,t.server||""].join(" ").toLowerCase().includes(keyword));
  }).sort((a,b)=>Number(b.calls||0)-Number(a.calls||0)||Number(b.name==="add_reminder")-Number(a.name==="add_reminder")||a.name.localeCompare(b.name));
  document.getElementById("toolCatalog").innerHTML=tools.length?paged(tools,"toolCatalog",6).map(t=>{
    const category=toolCategoryOf(t),p=TOOL_PRESENTATION[t.name]||[TOOL_NAME[t.name]||t.name,t.source==="mcp"?"由外部服务提供的工具":"桌宠已登记的工具"];
    const blocked=t.allowlisted===false,confirmation=Number(t.risk_level)>=2;
    const status=blocked?"白名单拦截":confirmation?"需要确认":"已登记";
    return '<article class="tool-row"><span class="today-symbol">'+icon(({daily:"clock",files:"book",system:"gauge",voice:"voice"})[category])+'</span><div class="tool-row-copy"><b>'+esc(p[0])+'</b><p>'+esc(p[1])+'</p></div><span class="today-pill '+(blocked||confirmation?"warn":"")+'">'+status+'</span><details class="tool-info"><summary>详情</summary><div class="surface-note"><b>'+esc(t.name)+'</b><br>来源：'+esc(t.server|| (t.source==="mcp"?"外部服务":"内置工具"))+' · 解锁等级：'+(t.unlock_level==null?"未标注":"Lv."+esc(t.unlock_level))+'<br>风险：'+esc(t.risk_label||"未分类")+' · 白名单：'+(t.allowlisted==null?"未知":t.allowlisted?"允许":"拦截")+'<br>调用 '+fmtNum(t.calls)+' 次 · 失败 '+fmtNum(t.failures)+' 次<br>实际可用性还取决于桌宠等级与对应服务状态。</div></details></article>';
  }).join(""):'<div class="inbox-empty">'+(keyword||toolCategory!=="all"?"没有找到符合条件的工具。":"暂时没有工具清单。")+'</div>';
  document.getElementById("toolCatalogPager").innerHTML=pagerBar(tools.length,"toolCatalog",6,true);
}
function initWorkspaceSurfaces(){
  Object.entries(TOOL_PRESENTATION).forEach(([key,p])=>{TOOL_NAME[key]=p[0];});
  document.getElementById("toolSearch").oninput=()=>{delete pgState.toolCatalog;if(state.tools)renderToolCatalog(state.tools[0]);};
  document.getElementById("toolCategories").onclick=e=>{
    const b=e.target.closest("[data-tool-category]");if(!b)return;
    toolCategory=b.dataset.toolCategory;delete pgState.toolCatalog;
    document.querySelectorAll("[data-tool-category]").forEach(x=>{x.classList.toggle("active",x===b);x.setAttribute("aria-pressed",String(x===b));});
    if(state.tools)renderToolCatalog(state.tools[0]);
  };
  document.querySelector("[data-memory-switch]").onclick=()=>{
    document.querySelector('#memMode [data-mode="'+(memMode==="net"?"list":"net")+'"]').click();
  };
}
function companionToast(message){
  const el=document.getElementById("actionToast");
  el.textContent=message;el.hidden=false;
  clearTimeout(companionToastTimer);companionToastTimer=setTimeout(()=>el.hidden=true,5000);
}
function inboxCounts(counts){
  const unread=Number(counts.unread||0),badge=document.getElementById("inboxBadge");
  badge.textContent=unread>99?"99+":String(unread);badge.hidden=!unread;
  document.getElementById("headerUnread").textContent=unread?"("+unread+")":"";
  // 读屏软件读的是 aria-label，不读 badge 里的数字 —— 未读数要同步进标签
  const inboxBtn=document.getElementById("headerInboxBtn");
  if(inboxBtn)inboxBtn.setAttribute("aria-label",unread>0?("打开收件箱（"+unread+" 条未读）"):"打开收件箱");
}
async function refreshUnread(){
  if(document.hidden)return;
  try{inboxCounts((await api("/api/inbox/counts")).counts||{});}catch(_){}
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
async function refreshReminderManager(){
  const list=document.getElementById("reminderManagerList");
  list.textContent="正在读取提醒…";
  try{
    const data=await api("/api/today");
    if(!data.connected)throw new Error("桌宠未连接，请启动桌宠后刷新");
    const reminders=(data.reminders||[]).slice().sort((a,b)=>a.fire_at-b.fire_at);
    list.innerHTML=reminders.length?reminders.map(r=>'<div class="reminder-manager-row"><div><strong>'+esc(r.text)+'</strong><p class="hint">'+esc(new Date(r.fire_at*1000).toLocaleString('zh-CN',{hour12:false}))+'</p></div><button type="button" class="btn ghost" data-cancel-reminder="'+esc(r.id)+'">取消提醒</button></div>').join(""):'<p class="hint">当前没有待触发的提醒。</p>';
  }catch(error){list.textContent=error.message;}
}
let todaySignature="";
function companionAvatar(data, name){
  return data.avatar?'<img class="today-avatar" src="/api/avatar?path='+encodeURIComponent(data.avatar)+'&v='+encodeURIComponent(data.avatar_revision||'')+'" alt="'+esc(name)+'">':'<div class="today-monogram" aria-hidden="true">'+esc(name.slice(0,1))+'</div>';
}
function todayMeter(label, value, color){
  const number=Number(value),valid=value!=null&&Number.isFinite(number),amount=valid?Math.max(0,Math.min(100,number)):0;
  return '<div class="today-meter"><div><span>'+label+'</span><small>'+(valid?number.toFixed(1)+' / 100':'暂不可用')+'</small></div><div class="today-meter-track" role="meter" aria-label="'+label+'" aria-valuemin="0" aria-valuemax="100" aria-valuenow="'+amount+'"><span style="width:'+amount+'%;background:'+(/^[a-z]+$/.test(color)?'var(--'+color+')':color)+'"></span></div></div>';
}
function loadToday(force=false){
  if(document.hidden)return Promise.resolve();
  if(todayRequest)return force?todayRequest.then(()=>loadToday()):todayRequest;
  todayRequest=fetchToday().finally(()=>todayRequest=null);
  return todayRequest;
}
async function fetchToday(){
  const data=await api("/api/today"),p=data.pet||{},name=data.character||"桌宠",inbox=data.inbox||{},now=Date.now();
  inboxCounts(inbox.counts||{});
  const signature=JSON.stringify([data,Math.floor(now/60000)]);
  if(document.body.dataset.view==='today')document.getElementById("pageDesc").textContent='不着急。先看看'+name+'，再开始今天的事。';
  if(signature===todaySignature)return;
  const avatar=companionAvatar(data,name),disabled=data.connected?'':' disabled';
  const reminders=(data.reminders||[]).filter(r=>Number.isFinite(Number(r.fire_at))).sort((a,b)=>a.fire_at-b.fire_at),next=reminders[0];
  const minutes=next?Math.ceil((next.fire_at*1000-now)/60000):0;
  const reminder=next?'<div class="next-reminder">'+esc(new Date(next.fire_at*1000).toLocaleTimeString('zh-CN',{hour:'2-digit',minute:'2-digit',hour12:false}))+'</div><p class="reminder-text">'+esc(next.text)+'</p><p class="hint">照顾好自己，也是一件正经事。</p><div class="today-actions"><span class="today-pill">'+(minutes>0?'还有 '+minutes+' 分钟':'已到提醒时间')+'</span><button type="button" class="btn ghost" data-manage-reminders="true"'+disabled+'>管理提醒 '+icon('arrow-right')+'</button></div>':'<div class="next-reminder no-reminders">暂时没有提醒</div><p class="hint">'+(data.connected?'在聊天里说「十分钟后提醒我休息」，把小事交给我。':'连接桌宠后，待响铃的提醒会显示在这里。')+'</p><button type="button" class="btn ghost" data-companion="open_chat"'+disabled+'>聊聊今天的安排 '+icon('arrow-right')+'</button>';
  const statuses={ok:'已完成',done:'已完成',success:'已完成',chat:'正常对话',error:'未完成',failed:'未完成',failure:'未完成',provider_error:'模型请求失败',partial:'部分完成',unknown:'结果待核对',awaiting_confirmation:'等待确认',rejected_by_user:'用户拒绝',blocked_by_policy:'策略限制',running:'进行中',pending:'等待中',interrupted:'已中断',cancelled:'已取消'};
  const runs=(data.runs||[]).slice(0,2).map(r=>'<button type="button" class="today-conversation" data-run-id="'+esc(r.id)+'"><span class="today-symbol">'+icon('chat')+'</span><span class="today-conversation-copy"><span>'+esc(r.goal||r.user_text||r.input||'一段对话')+'</span><small>'+esc(r.started_at?new Date(r.started_at*1000).toLocaleTimeString('zh-CN',{hour:'2-digit',minute:'2-digit'}):'已保存')+' · '+esc(statuses[runStatus(r)]||r.status||'会话记录')+'</small></span>'+icon('arrow-right')+'</button>').join('');
  const unread=Number((inbox.counts||{}).unread||0),stateAvailable=p.exists!==false&&!p.error;
  document.getElementById("todayContent").innerHTML=
    '<section class="today-card today-hero"><div class="today-hero-copy"><div class="today-caption">A LITTLE COMPANY, EVERY DAY</div><h2>有好好休息吗？<br>我一直都在。</h2><p>'+esc(name)+(data.connected?'在这里，想陪你聊聊。':'暂未连接，回忆和消息依然留在这里。')+'</p><div class="today-actions"><button type="button" class="btn primary" data-companion="open_chat"'+disabled+'>和我聊聊</button><button type="button" class="btn" data-go="settings">看看桌宠</button></div></div><div class="today-portrait">'+avatar+'</div></section>'+
    '<section class="panel today-card today-reminder"><div class="today-heading"><h2>下一个提醒</h2>'+icon('clock')+'</div>'+reminder+'</section>'+
    '<section class="today-daily"><div class="today-heading"><h2>陪伴小事</h2><span class="hint">今天想做什么？</span></div><div class="today-quick"><button type="button" class="btn" data-companion="open_chat"'+disabled+'>'+icon('chat')+'聊一会儿</button><button type="button" class="btn" data-companion="open_pet_panel"'+disabled+'>'+icon('cup')+'喂点好吃的</button><button type="button" class="btn" data-go="voice">'+icon('voice')+'听听声音</button><button type="button" class="btn" data-companion="checkin"'+(data.checked_in?' disabled':disabled)+'>'+icon('gift')+(data.checked_in?'今日已签到':'每日签到')+'</button></div><section class="panel today-card today-recent"><div class="today-heading"><h2>最近的对话</h2><button type="button" class="btn ghost" data-go="runs">全部记录 '+icon('arrow-right')+'</button></div>'+(runs||'<p class="hint today-blank">还没有会话记录。从一句问候开始吧。</p>')+'</section></section>'+
    '<section class="panel today-card today-status"><div class="today-heading"><h2>桌宠的小状态</h2><span class="today-pill">'+(stateAvailable&&p.level!=null?'Lv. '+esc(p.level):'待连接')+'</span></div>'+todayMeter('心情',stateAvailable?p.feeling:null,'accent')+todayMeter('体力',stateAvailable?p.strength:null,'green')+todayMeter('饱食',stateAvailable?p.strength_food:null,'amber')+'<div class="today-status-footer"><span class="hint">'+(unread?'还有 '+unread+' 条未读消息':'消息都安顿好啦')+'</span><button type="button" class="btn ghost" data-go="inbox">去看看 '+icon('arrow-right')+'</button></div></section>';
  document.getElementById("todayDate").textContent=new Date().toLocaleDateString('zh-CN',{month:'long',day:'numeric',weekday:'long'});
  const preview=document.getElementById("petPreview");
  if(preview)preview.innerHTML='<div class="pet-preview-stage">'+avatar+'<span class="today-pill">当前角色头像</span></div><div class="pet-preview-caption"><div><b>'+esc(name)+'</b><p>'+(data.connected?'陪你度过今天':'桌宠暂未连接')+'</p></div><button type="button" class="btn ghost" data-go="state">状态与成长 '+icon('arrow-right')+'</button></div>';
  document.getElementById("sidebarCompanion").innerHTML=avatar+'<div><b>'+esc(name)+'</b><small>陪你度过今天</small></div>';
  todaySignature=signature;
}

let inboxRequest=null;
const inboxReading=new Set();
async function loadInbox(){
  const requestKey=JSON.stringify([INBOX.category,INBOX.status,INBOX.archived,INBOX.offset]);
  if(inboxRequest&&inboxRequest.key===requestKey)return inboxRequest.promise;
  const request={key:requestKey};
  inboxRequest=request;
  request.promise=fetchInbox().finally(()=>{if(inboxRequest===request)inboxRequest=null;});
  return request.promise;
}
async function fetchInbox(){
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
  INBOX.items=(data.items||[]).map(n=>inboxReading.has(n.id)?{...n,read_at:n.read_at||Date.now()/1000}:n);INBOX.total=data.total||0;inboxCounts(data.counts||{});
  if(INBOX.offset&&INBOX.offset>=INBOX.total){INBOX.offset=Math.max(0,Math.floor((INBOX.total-1)/30)*30);return fetchInbox();}
  const signature=JSON.stringify([query.toString(),INBOX.selected,data]);
  if(signature===INBOX.signature)return;
  INBOX.signature=signature;
  renderInboxList();
  const selected=INBOX.items.find(n=>n.id===INBOX.selected);
  renderInboxDetail(selected);
}
function renderInboxList(){
  const scroll=document.getElementById("inboxList").scrollTop;
  const labels={reminder:"提醒",task:"任务",system:"系统",email:"邮件"};
  document.getElementById("inboxList").innerHTML=INBOX.items.length?INBOX.items.map(n=>'<button type="button" class="inbox-row'+(n.id===INBOX.selected?' active':'')+'" data-notification="'+esc(n.id)+'" aria-pressed="'+String(n.id===INBOX.selected)+'"><b>'+(!n.read_at?'<span class="inbox-unread" aria-label="未读"></span>':'')+esc(n.title)+'</b><p>'+esc(n.body.slice(0,180))+'</p><small>'+labels[n.category]+' · '+(n.handled_at?'已处理':'待处理')+' · '+esc(new Date(n.created_at*1000).toLocaleString())+'</small></button>').join(""):'<div class="inbox-empty"><h3>'+ (INBOX.archived?'没有归档消息':'暂无符合条件的消息')+'</h3><p>提醒与任务结果会保存在收件箱。</p></div>';
  document.getElementById("inboxPager").innerHTML=INBOX.total>30?'<div class="pager"><span class="pg-info">'+(INBOX.offset+1)+'–'+Math.min(INBOX.offset+30,INBOX.total)+' / '+INBOX.total+'</span><div class="pg-btns"><button type="button" data-inbox-page="-1"'+(!INBOX.offset?' disabled':'')+'>上一页</button><button type="button" data-inbox-page="1"'+(INBOX.offset+30>=INBOX.total?' disabled':'')+'>下一页</button></div></div>':'';
  document.getElementById("inboxList").scrollTop=scroll;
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
  const unread=!n.read_at;
  if(unread){n.read_at=Date.now()/1000;inboxReading.add(id);}
  renderInboxList();renderInboxDetail(n);
  if(unread){
    try{
      await apiRaw("/api/inbox/"+encodeURIComponent(id),{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({action:"read"})});
    }catch(e){n.read_at=null;companionToast("已读状态未保存："+e.message);}
    finally{inboxReading.delete(id);INBOX.signature="";loadInbox().catch(()=>{});}
  }
}
async function loadVoiceJobs(){
  if(voiceJobsLoading)return;
  voiceJobsLoading=true;
  try{
    const data=await api("/api/voice/jobs"),items=data.items||[];
    document.getElementById("voiceJobCount").textContent=items.filter(j=>j.state==="pending").length+" 项进行中";
    const signature=JSON.stringify(items.map(({updated,...rest})=>rest));
    if(signature===voiceJobsSignature)return;
    if([...document.querySelectorAll("#voiceJobs audio")].some(a=>!a.paused))return;
    voiceJobsSignature=signature;
    voiceJobItems=items;
    renderVoiceJobs();
  }finally{voiceJobsLoading=false;}
}
function renderVoiceJobs(){
  const items=voiceJobItems||[],states={pending:"合成中",done:"已完成",failed:"失败",cancelled:"已取消"};
  document.getElementById("voiceJobs").innerHTML=items.length?paged(items,"voiceJobs",VOICE_JOB_PAGE).map(j=>'<article class="voice-model-card" style="margin-top:12px"><b>'+esc(j.text||j.id)+'</b><small>'+esc(j.queued?"排队中":j.stage||states[j.state]||j.state)+' · '+esc(new Date((j.created||j.updated||0)*1000).toLocaleString())+'</small>'+(j.error?'<p class="hint warn">'+esc(j.error)+'</p>':'')+(j.has_audio?'<audio controls preload="none" src="/api/voice/jobs/'+encodeURIComponent(j.id)+'/audio" aria-label="播放合成结果"></audio>':'')+(j.state==="pending"?'<button type="button" class="btn" data-voice-job="'+esc(j.id)+'" data-job-action="cancel">取消合成</button>':j.retryable&&["failed","cancelled"].includes(j.state)?'<button type="button" class="btn" data-voice-job="'+esc(j.id)+'" data-job-action="retry">重新合成</button>':'')+'</article>').join(""):'<div class="inbox-empty">还没有合成任务。你可以在聊天中让桌宠朗读或唱歌。</div>';
  const pager=document.getElementById("voiceJobsPager");
  if(pager)pager.innerHTML=pagerBar(items.length,"voiceJobs",VOICE_JOB_PAGE,true);
}
async function loadVoiceProfiles(){
  const data=await api("/api/voice/profiles");
  voiceProfiles=data.items||[];
  renderVoiceProfiles();
}
function renderVoiceProfiles(){
  const selected=SETTINGS.draft.current_voice??SETTINGS.values.current_voice;
  const serviceOn=SETTINGS.values.voice_service_enabled!==false;
  const engine=SETTINGS.draft.tts_engine??SETTINGS.values.tts_engine;
  const model=SETTINGS.draft.xiaomi_model??SETTINGS.values.xiaomi_model??"";
  const ref=SETTINGS.draft.xiaomi_ref_audio??SETTINGS.values.xiaomi_ref_audio??"";
  const wave='<div class="voice-wave" aria-hidden="true">'+[12,20,15,30,23,36,18,27,13,24,31,17,26,20,12,24,15,30,18,12].map(h=>'<i style="height:'+h+'px"></i>').join("")+'</div>';
  document.getElementById("voiceModelCards").innerHTML=voiceProfiles.length?voiceProfiles.map(v=>{
    const unsupported=v.ref_audio&&["openai","minimax"].includes(engine);
    const bound=!unsupported&&selected===v.name&&(engine!=="xiaomi"||!v.ref_audio||String(model).includes("voiceclone"));
    const custom=bound&&engine==="xiaomi"&&ref&&ref!==v.ref_audio;
    const preview=serviceOn&&!unsupported&&(!v.ref_audio||engine!=="xiaomi"||String(model).includes("voiceclone"));
    const label=custom?"自定义参考 · 小米云端克隆":v.ref_audio&&engine==="xiaomi"?"参考音色 · 小米云端克隆":VOICE_ENGINE_LABEL[v.engine]||v.engine||"当前引擎";
    return '<article class="voice-profile-card'+(bound?' selected':'')+'"><div class="surface-head"><b>'+esc(v.name)+'</b><span class="today-pill">'+(bound?'当前音色':'参考音色')+'</span></div><p>'+esc(label)+'</p>'+wave+'<div class="today-actions"><button type="button" class="btn" data-voice-preview="'+esc(v.name)+'"'+(preview?'':' disabled title="请选用支持参考音频的引擎并保存后试听"')+'>试听一句</button><button type="button" class="btn ghost" data-voice-profile="'+esc(v.name)+'"'+(bound||unsupported?' disabled':'')+'>'+(bound?'已选用':unsupported?'使用平台音色 ID':'选用')+'</button></div></article>';
  }).join(""):'<div class="inbox-empty">'+icon("voice",32)+'<h3>先连接一个熟悉的声音</h3><p>当前没有可选音色，可在下方选择语音引擎并填写音色。</p></div>';
}
function selectVoiceProfile(profile){
  const engine=SETTINGS.draft.tts_engine??SETTINGS.values.tts_engine;
  if(profile.ref_audio&&["minimax","openai"].includes(engine)){
    companionToast("当前服务使用平台音色 ID；复用本地参考音频请先选择小米克隆或 GPT-SoVITS。");
    return;
  }
  SETTINGS.draft.current_voice=profile.name;
  if(profile.ref_audio&&engine==="xiaomi"){
    Object.assign(SETTINGS.draft,{xiaomi_model:"mimo-v2.5-tts-voiceclone",xiaomi_ref_audio:profile.ref_audio});
  }else if(profile.engine==="gptsovits"){
    Object.assign(SETTINGS.draft,{tts_engine:"gptsovits",gptsovits_ref_audio:profile.ref_audio,gptsovits_prompt_text:profile.prompt_text});
  }
  renderSettings();updateSettingsDirtyCount();renderVoiceProfiles();
}
function initCompanion(){
  initMail();
  document.addEventListener("input",e=>captureSettingsDraft(e.target));
  document.addEventListener("change",e=>{
    captureSettingsDraft(e.target);
    if(["tts_engine","voice_service_enabled"].includes(e.target.dataset.set)){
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
  document.getElementById("reminderManagerClose").onclick=()=>document.getElementById("reminderManager").close();
  document.getElementById("reminderManagerRefresh").onclick=refreshReminderManager;
  document.getElementById("inboxStatus").onchange=e=>{INBOX.status=e.target.value;INBOX.offset=0;loadTab("inbox");};
  document.getElementById("inboxArchived").onchange=e=>{INBOX.archived=e.target.checked;INBOX.offset=0;loadTab("inbox");};
  document.getElementById("inboxRefresh").onclick=()=>loadTab("inbox");
  document.getElementById("inboxHandleAll").onclick=async e=>{
    const btn=e.currentTarget;
    if(!window.confirm("把当前筛选下的待处理消息一次处理完？\n\n（提醒也会顺带撤掉桌宠那边的闹钟）"))return;
    btn.disabled=true;
    try{
      const result=await apiRaw("/api/inbox/bulk",{method:"POST",headers:{"Content-Type":"application/json"},
        body:JSON.stringify({action:"handle",category:INBOX.category,status:INBOX.status,archived:INBOX.archived})});
      companionToast(result.handled?"已处理 "+result.handled+" 条消息":"没有待处理的消息");
      INBOX.signature="";
      await loadInbox();
    }catch(error){companionToast("没能全部处理："+error.message);}
    finally{btn.disabled=false;}
  };
  document.getElementById("inboxCategories").addEventListener("click",e=>{
    const b=e.target.closest("[data-category]");if(!b)return;
    INBOX.category=b.dataset.category;INBOX.offset=0;
    document.querySelectorAll("[data-category]").forEach(x=>{x.classList.toggle("active",x===b);x.setAttribute("aria-selected",String(x===b));});
    loadTab("inbox");
  });
  document.addEventListener("click",async e=>{
    const b=e.target.closest("button");if(!b)return;
    if(b.dataset.voiceProfile){
      const profile=voiceProfiles.find(v=>v.name===b.dataset.voiceProfile);
      if(profile)selectVoiceProfile(profile);
    }
    if(b.dataset.voicePreview)await companionAction("preview_voice",{voice:b.dataset.voicePreview,text:document.getElementById("voicePreviewText").value},b);
    if(b.dataset.voiceJob){
      b.disabled=true;
      try{const result=await apiRaw("/api/voice/jobs/"+encodeURIComponent(b.dataset.voiceJob),{method:"POST",headers:{"content-type":"application/json"},body:JSON.stringify({action:b.dataset.jobAction})});companionToast(result.message||"已受理");await loadVoiceJobs();}
      catch(error){companionToast(error.message);b.disabled=false;}
    }
    if(b.dataset.manageReminders){document.getElementById("reminderManager").showModal();await refreshReminderManager();}
    if(b.dataset.cancelReminder&&window.confirm("确定取消这条提醒吗？")){
      const result=await companionAction("reminder_delete",{reminder_id:b.dataset.cancelReminder},b);
      if(result){todaySignature="";await refreshReminderManager();await loadToday();}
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
  async function refreshMessages(){
    try{
      if(state.auto&&!document.hidden){
        if(state.tab==="inbox"){
          if(INBOX.category==="email")await Promise.all([loadInbox(),refreshUnread()]);else await loadInbox();
        }else await refreshUnread();
      }
    }catch(_){}
  }
  async function pollMessages(){await refreshMessages();setTimeout(pollMessages,1000);}
  pollMessages();
  document.addEventListener("visibilitychange",()=>{if(!document.hidden)refreshMessages();});
  window.addEventListener("focus",refreshMessages);
  window.addEventListener("beforeunload",e=>{if(Object.keys(SETTINGS.draft).length){e.preventDefault();e.returnValue="";}});
  document.addEventListener("play",e=>{if(e.target.tagName==="AUDIO")document.querySelectorAll("audio").forEach(a=>{if(a!==e.target)a.pause();});},true);
}
