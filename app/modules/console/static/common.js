"use strict";
const $ = (s, el=document) => el.querySelector(s);
const $$ = (s, el=document) => [...el.querySelectorAll(s)];

// 统一 SVG 线条图标（Lucide 风格，currentColor；不使用 emoji，唯一例外是 logo 的鲸鱼）
const ICONS = {
  home:'<path d="m3 10 9-7 9 7v11h-6v-7H9v7H3z"/>',
  mail:'<rect x="3" y="5" width="18" height="14" rx="1"/><path d="m3 6 9 7 9-7"/>',
  voice:'<path d="M4 10v4m4-8v12m4-15v18m4-14v10m4-7v4"/>',
  cup:'<path d="M5 4h11v10a5 5 0 0 1-10 0V4m10 1h2a3 3 0 0 1 0 6h-2M3 21h16"/>',
  gift:'<rect x="3" y="8" width="18" height="4" rx="1"/><path d="M5 12v9h14v-9M12 8v13m0-13C4 8 5 1 9 3c2 1 3 5 3 5s1-4 3-5c4-2 5 5-3 5"/>',
  book:'<rect x="5" y="3" width="14" height="18" rx="1"/><path d="M9 3v7l3-2 3 2V3M9 14h6m-6 3h6"/>',
  chart:'<path d="M4 3v18h17M9 15v-5m5 5V5m5 10V8"/>',
  bell:'<path d="M18 8a6 6 0 0 0-12 0c0 7-3 7-3 9h18c0-2-3-2-3-9M10 21h4"/>',

  'arrow-right':'<path d="M5 12h14m-6-6 6 6-6 6"/>',
  chat:'<path d="M21 11.5a8.38 8.38 0 0 1-.9 3.8 8.5 8.5 0 0 1-7.6 4.7 8.38 8.38 0 0 1-3.8-.9L3 21l1.9-5.7a8.38 8.38 0 0 1-.9-3.8 8.5 8.5 0 0 1 4.7-7.6 8.38 8.38 0 0 1 3.8-.9h.5a8.48 8.48 0 0 1 8 8v.5z"/>',
  heart:'<path d="M20.84 4.61a5.5 5.5 0 0 0-7.78 0L12 5.67l-1.06-1.06a5.5 5.5 0 0 0-7.78 7.78l1.06 1.06L12 21.23l7.78-7.78 1.06-1.06a5.5 5.5 0 0 0 0-7.78z"/>',
  check:'<path d="M22 11.08V12a10 10 0 1 1-5.93-9.14"/><polyline points="22 4 12 14.01 9 11.01"/>',
  wrench:'<path d="M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.77-3.77a6 6 0 0 1-7.94 7.94l-6.91 6.91a2.12 2.12 0 0 1-3-3l6.91-6.91a6 6 0 0 1 7.94-7.94l-3.76 3.76z"/>',
  zap:'<polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2"/>',
  clock:'<circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/>',
  brain:'<path d="M9.5 2A2.5 2.5 0 0 1 12 4.5v15a2.5 2.5 0 0 1-4.96.44 2.5 2.5 0 0 1-2.96-3.08 3 3 0 0 1-.34-5.58 2.5 2.5 0 0 1 1.32-4.24 2.5 2.5 0 0 1 1.98-3A2.5 2.5 0 0 1 9.5 2Z"/><path d="M14.5 2A2.5 2.5 0 0 0 12 4.5v15a2.5 2.5 0 0 0 4.96.44 2.5 2.5 0 0 0 2.96-3.08 2.5 2.5 0 0 0-.34-5.58 2.5 2.5 0 0 0-1.32-4.24 2.5 2.5 0 0 0-1.98-3A2.5 2.5 0 0 0 14.5 2Z"/>',
  search:'<circle cx="11" cy="11" r="8"/><line x1="21" y1="21" x2="16.65" y2="16.65"/>',
  compass:'<circle cx="12" cy="12" r="10"/><polygon points="16.24 7.76 14.12 14.12 7.76 16.24 9.88 9.88 16.24 7.76"/>',
  eye:'<path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"/><circle cx="12" cy="12" r="3"/>',
  info:'<circle cx="12" cy="12" r="10"/><line x1="12" y1="16" x2="12" y2="12"/><line x1="12" y1="8" x2="12.01" y2="8"/>',
  xcircle:'<circle cx="12" cy="12" r="10"/><line x1="15" y1="9" x2="9" y2="15"/><line x1="9" y1="9" x2="15" y2="15"/>',
  alert:'<path d="M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/><line x1="12" y1="9" x2="12" y2="13"/><line x1="12" y1="17" x2="12.01" y2="17"/>',
  hourglass:'<path d="M5 22h14M5 2h14M17 22v-4.17a2 2 0 0 0-.59-1.42L12 12l-4.41 4.41A2 2 0 0 0 7 17.83V22M7 2v4.17a2 2 0 0 0 .59 1.42L12 12l4.41-4.41A2 2 0 0 0 17 6.17V2"/>',
  dollar:'<line x1="12" y1="1" x2="12" y2="23"/><path d="M17 5H9.5a3.5 3.5 0 0 0 0 7h5a3.5 3.5 0 0 1 0 7H6"/>',
  gauge:'<path d="M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6z"/><path d="M16.24 7.76a6 6 0 0 1 0 8.49M7.76 16.25a6 6 0 0 1 0-8.49M19.07 4.93a10 10 0 0 1 0 14.14M4.93 19.07a10 10 0 0 1 0-14.14"/>',
  shield:'<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/>',
  layers:'<polygon points="12 2 2 7 12 12 22 7 12 2"/><polyline points="2 17 12 22 22 17"/><polyline points="2 12 12 17 22 12"/>',
};
function icon(name, size){
  return '<svg class="ic" width="'+(size||17)+'" height="'+(size||17)+'" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'+(ICONS[name]||"")+'</svg>';
}

const TOOL_NAME = {
  open_app:"打开应用", open_website:"打开网址", date_info:"查询日期",
  list_desktop_files:"查看桌面文件", desktop_control:"操作电脑",
};
const STATUS_CN = {success:"成功", failed:"失败", running:"进行中", cancelled:"已取消",
                  chat:"正常对话", failure:"失败", partial:"部分完成", provider_error:"模型请求失败",
                  unknown:"结果待核对", awaiting_confirmation:"等待确认", rejected_by_user:"用户拒绝", blocked_by_policy:"策略限制",
                  interrupted:"已中断"};
// 一条 run 现在该显示成什么状态。
// running 只对**还活着**的 run 成立：后端会算 run.alive（属主进程还在不在 /
// 收尾有没有落库），死了的必须显示「已中断」—— 显示「进行中」就是骗人。
function runStatus(r){
  if(!r) return "failed";
  if(String(r.status)==="running" && r.alive===false) return "interrupted";
  return String(r.status||"failed");
}
// 还活着、还在跑的 run
function runLive(r){ return !!r && String(r.status)==="running" && r.alive!==false; }
const MODE_CN = {react:"智能体", single:"单轮对话", mobile:"手机"};

function esc(s){return String(s==null?"":s)
  .replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;")
  .replace(/"/g,"&quot;").replace(/'/g,"&#39;");}

// 把绝对路径转成不含盘符/用户目录的短路径
function shortPath(p){
  if(!p) return "";
  p = String(p).replace(/\\/g,"/").replace(/^[a-zA-Z]:\/+/,"");
  var parts = p.split("/").filter(Boolean);
  var file = parts.length ? parts[parts.length-1] : p;
  var dir = parts.length>=2 ? parts[parts.length-2] : "";
  // 已知数据目录：保留「目录/文件名」（如 data/token-usage.jsonl）；其余只显示文件名
  if(/^(data|config|configs|logs|backups|assets|memory|memories|tmp)$/i.test(dir)){
    return dir.toLowerCase()+"/"+file;
  }
  return file;
}

function miniMd(text){
  let h = esc(text);
  h = h.replace(/(?:\x60){3}[\s\S]*?(?:\x60){3}/g, m => "<pre>"+esc(m.replace(/(?:\x60){3}[^\n]*\n?|(?:\x60){3}/g,""))+"</pre>");
  h = h.replace(/\x60([^\x60]+)\x60/g, "<code>$1</code>");
  h = h.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  h = h.replace(/\n/g, "<br>");
  return h;
}

function timeAgo(ts){
  if(!ts) return "—";
  const d = Date.now()/1000 - ts;
  if(d<60) return "刚刚";
  if(d<3600) return Math.floor(d/60)+" 分钟前";
  if(d<86400) return Math.floor(d/3600)+" 小时前";
  if(d<86400*7) return Math.floor(d/86400)+" 天前";
  const dt=new Date(ts*1000);
  return (dt.getMonth()+1)+"月"+dt.getDate()+"日";
}
function fmtTime(ts){
  if(!ts) return "—";
  const d=new Date(ts*1000);
  const p=n=>String(n).padStart(2,"0");
  return d.getFullYear()+"-"+p(d.getMonth()+1)+"-"+p(d.getDate())+" "+p(d.getHours())+":"+p(d.getMinutes())+":"+p(d.getSeconds());
}
function fmtDur(s){
  if(s==null||isNaN(s)) return "—";
  if(s<1) return Math.round(s*1000)+" ms";
  if(s<60) return s.toFixed(1)+" 秒";
  return Math.floor(s/60)+" 分 "+Math.round(s%60)+" 秒";
}
function fmtNum(n){
  const v=Number(n||0);
  return v.toLocaleString("zh-CN");
}
function fmtBytes(n){
  const v=Number(n||0);
  if(v<1024) return v+" B";
  if(v<1048576) return (v/1024).toFixed(1)+" KB";
  if(v<1073741824) return (v/1048576).toFixed(1)+" MB";
  return (v/1073741824).toFixed(2)+" GB";
}
function pct(x){ return (Math.round(Number(x||0)*10000)/100)+"%"; }
function badge(status){
  return '<span class="badge '+status+'">'+(STATUS_CN[status]||esc(status))+'</span>';
}
function kpi(k,v,x,cls){
  return '<div class="kpi"><div class="k">'+esc(k)+'</div><div class="v '+(cls||"")+'">'+v+'</div>'
    + '<div class="x">'+(x||"")+'</div></div>';
}
function barRow(name, val, total, color){
  const p=total? Math.round(val/total*100) : 0;
  return '<div class="bar-row">'
    + '<div class="name">'+name+'</div>'
    + '<div class="track"><div class="fill" style="width:'+Math.max(p,val?6:0)+'%;'+(color?('background:'+color+';'):"")+'">'+val+'</div></div>'
    + '</div>';
}
function emptyBox(text, ico){
  return '<div class="empty" style="min-height:180px;grid-column:1/-1;"><div class="big">'+icon(ico||"info",40)+'</div><div>'+esc(text)+'</div></div>';
}

const state = {
  stats:null, runs:[], selectedId:null, filter:"all", kw:"",
  detail:null, auto:true, companion:null, tab:"today",
  maintOn:false, memory:null, health:null, voice:null,
};

/* ============ 外观主题（浅色 / 深色 / 跟随系统） ============ */
let themeMode=(function(){try{return localStorage.getItem("dash-theme")||"system";}catch(_){return "system";}})();
const themeMedia=window.matchMedia?window.matchMedia("(prefers-color-scheme: dark)"):null;
function applyTheme(){
  const dark=themeMode==="dark"||(themeMode==="system"&&themeMedia&&themeMedia.matches);
  document.documentElement.setAttribute("data-theme",dark?"dark":"light");
  $$("#appearanceRow .theme-btn").forEach(function(b){b.classList.toggle("active",b.dataset.theme===themeMode);});
}
async function setThemeMode(mode){
  themeMode=mode;
  try{localStorage.setItem("dash-theme",mode);}catch(_){}
  applyTheme();
  try{
    const result=await apiRaw("/api/settings",{method:"POST",headers:{"content-type":"application/json"},body:JSON.stringify({changes:{ui_theme:mode}})});
    if(!result.ok)companionToast("控制台主题已切换；桌面主题未同步："+(result.error||"桌宠未连接"));
  }catch(e){companionToast("控制台主题已切换；桌面主题未同步："+e.message);}
}
$$("#appearanceRow .theme-btn").forEach(function(b){b.onclick=function(){setThemeMode(b.dataset.theme);};});
if(themeMedia&&themeMedia.addEventListener)themeMedia.addEventListener("change",function(){if(themeMode==="system")applyTheme();});
applyTheme();
let memMode="net";

/* ============ 通用分页（零依赖，只切显示不改数据） ============ */
const PG_DEFAULT_SIZE=15;
const pgState={};
function pgPage(key,total,size){
  const pages=Math.max(1,Math.ceil(total/size));
  let p=pgState[key]||1;
  if(p>pages)p=pages;
  if(p<1)p=1;
  pgState[key]=p;
  return p;
}
function paged(arr,key,size){
  size=size||PG_DEFAULT_SIZE;
  const p=pgPage(key,arr.length,size);
  const start=(p-1)*size;
  return arr.slice(start,start+size);
}
function pagerBar(total,key,size,standalone){
  size=size||PG_DEFAULT_SIZE;
  if(total<=size)return "";
  const pages=Math.ceil(total/size);
  const p=pgPage(key,total,size);
  const from=(p-1)*size+1,to=Math.min(p*size,total);
  const seq=[];
  for(let i=1;i<=pages;i++){
    if(i===1||i===pages||(i>=p-1&&i<=p+1))seq.push(i);
    else if(seq.length&&seq[seq.length-1]!=="…")seq.push("…");
  }
  const kq="'"+key+"'";
  const nums=seq.map(i=>i==="…"
    ?'<span class="pg-gap">…</span>'
    :'<button type="button" class="'+(i===p?"active":"")+'" onclick="goPage('+kq+','+i+')">'+i+'</button>').join("");
  return '<div class="pager'+(standalone?" standalone":"")+'">'
    +'<span class="pg-info">'+from+'-'+to+' / '+fmtNum(total)+'</span>'
    +'<div class="pg-btns">'
    +'<button type="button" '+(p===1?"disabled":"")+' onclick="goPage('+kq+','+(p-1)+')">上一页</button>'
    +nums
    +'<button type="button" '+(p===pages?"disabled":"")+' onclick="goPage('+kq+','+(p+1)+')">下一页</button>'
    +'</div></div>';
}
function goPage(key,page){
  pgState[key]=page;
  const fn=PG_RENDER[key];
  if(fn)fn();
}

async function api(path){
  const r = await fetch(path);
  if(!r.ok) throw new Error(path+" "+r.status);
  return r.json();
}
async function apiRaw(path, opts){
  const r = await fetch(path, opts);
  let body=null;
  try{ body = await r.json(); }catch(_){ body=null; }
  if(!r.ok){
    const msg = (body && (body.detail||body.message)) || (r.status+" "+r.statusText);
    throw new Error(String(msg));
  }
  return body;
}
