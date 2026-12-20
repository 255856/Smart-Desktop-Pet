"use strict";
(() => {
  const root = $("#mobileSetup");
  if (!root) return;
  const groups = {basic:"状态、天气、提醒、投喂和动作", sync:"双向同步电脑聊天（最近 20 条）",
    memory:"召回与新增长期记忆", mail:"查询联系人与邮件、发送邮件", desktop:"打开应用与桌面操作", notes:"读写手机便签",
    voice:"语音转文字", mirror:"同步 Live2D 画面与表情"};
  // 控制台进程会缓存整页 HTML。刷新旧页面也要同时更新入口按钮和点击行为。
  $("#mobileOff").innerHTML = '<label>私网地址 <input id="mobileHost" placeholder="留空自动检测" type="url"></label>'+
    '<button type="button" class="btn primary" data-mobile="start">开启手机连接</button>'+
    '<button type="button" class="btn" data-mobile="local">仅本机试用</button>';
  const host = $("#mobileHost"), result = $("#mobileNetwork"), mode = $("summary + p", root);
  const offHint = "仅在本次运行开启。手机连接会自动检查 Tailscale 私网转发。";
  const localHint = "仅本机试用，手机无法访问。要连接手机，请关闭入口后点「开启手机连接」。";
  mode.textContent = offHint;
  let timer, expiry, busy = false, fingerprint = "", activeOrigin = "";
  $("#mobileCheck").onclick = ()=>manage("check");
  host.oninput = ()=>{ result.textContent = ""; };
  async function checkNetwork(){
    result.textContent = "正在检查电脑连接…";
    let info;
    try {
      info = await apiRaw("/api/mobile/network");
    } catch {
      result.textContent = "检查失败，请刷新控制台后重试。";
      return;
    }
    const address = host.value.trim().toLowerCase().replace(/\/+$/, "");
    const expected = activeOrigin || address;
    if (activeOrigin.startsWith("http://")) {
      result.textContent = info.origin ? "已检测到私网转发 "+info.origin+"，当前仍为「仅本机试用」。" : info.message;
      return;
    }
    if (info.origin && expected && expected !== info.origin) {
      result.textContent = "私网转发地址 "+info.origin+" 与"+(activeOrigin ?
        "当前入口不一致。请关闭入口后重新开启手机连接。" : "填写的地址不一致。请核对，或清空地址后重试。");
      return;
    }
    if (!info.origin) {
      result.textContent = info.message || "未检测到私网转发，请检查 Tailscale。";
      if (!info.manual || activeOrigin) return;
      result.textContent += " 已自行核对私网转发时，可手动填写 HTTPS 地址。";
      if (!address) return;
    } else {
      result.textContent = activeOrigin ? info.message : "已检测到私网转发 "+info.origin+"，可开启手机连接。";
    }
    const origin = info.origin || address;
    if (!origin.startsWith("https://")) {
      result.textContent = "请填写 Tailscale 提供的 HTTPS 私网地址。本机试用请使用单独的按钮。";
      return;
    }
    return {origin, verified:!!info.origin};
  }
  function clearCode(){
    $("#mobileCode").hidden = true;
    $("#mobileCode img").removeAttribute("src");
    $("#mobileCode code").textContent = "";
    clearTimeout(expiry);
  }
  function render(data){
    $("#mobileOn").hidden = !data.enabled;
    $("#mobileOff").hidden = !!data.enabled;
    const origin = data.enabled ? data.origin : "";
    const local = origin.startsWith("http://");
    if (origin !== activeOrigin) {
      clearCode();
      result.textContent = "";
      activeOrigin = origin;
      mode.textContent = !origin ? offHint : local ? localHint :
        "私网入口已开启。重启桌宠后需重新开启，已配对的手机可用原浏览器访问。";
    }
    if (!data.enabled) {
      $("#mobileDevices").replaceChildren();
      $("#mobilePending").replaceChildren();
      fingerprint = "";
      return;
    }
    const url = $("#mobileUrl");
    url.href = data.origin;
    url.textContent = data.origin;
    if (data.qr) {
      clearCode();
      $("#mobileCode img").hidden = local;
      if (!local) $("#mobileCode img").src = data.qr;
      $("#mobileCode p").textContent = local ? "在本机打开上方链接并粘贴配对码，两分钟内有效。" :
        "用手机浏览器扫码或输入配对码。两分钟内有效，仅供本人使用。";
      $("#mobileCode code").textContent = data.key;
      $("#mobileCode").hidden = false;
      expiry = setTimeout(clearCode,120000);
    }
    const p = data.pending;
    if (p) clearCode();
    const pending = $("#mobilePending");
    if (!p) pending.replaceChildren();
    else if (pending.firstElementChild?.dataset.device !== p.id) {
      pending.innerHTML = '<div class="surface-actions" data-device="'+esc(p.id)+'"><b>'+esc(p.name)+
        ' · 核对数字 '+esc(p.code)+'</b><label><input type="checkbox" value="sync"> 同时双向同步电脑聊天（最近 20 条）</label>'+
        '<button class="btn primary" data-mobile="approve">数字相同，允许</button>'+
        '<button class="btn" data-mobile="reject">拒绝</button></div>';
    }
    const version = JSON.stringify(data.devices);
    if (version === fingerprint) return;
    fingerprint = version;
    $("#mobileDevices").innerHTML = data.devices.length ? '<p>手机问答会保存在电脑「会话记录」，标记为「手机」。开启双向同步后，手机与电脑聊天窗口还会共享最近的对话。更改授权会停止该设备正在执行的任务。</p>'+
      data.devices.map(d=>'<fieldset class="mobile-device" data-device="'+esc(d.id)+'"><legend>'+esc(d.name)+
        ' · '+new Date(d.expires*1000).toLocaleDateString()+' 到期</legend><div class="set-toggle-grid">'+
        Object.entries(groups).map(([k,label])=>'<label><input type="checkbox" value="'+k+'"'+
          (d.options.includes(k)?' checked':'')+'>'+label+'</label>').join("")+
        '</div><div class="surface-actions"><button class="btn" data-mobile="revoke">解除配对</button>'+
        '<button class="btn primary" data-mobile="permissions">保存授权</button></div></fieldset>').join("") :
      '<p class="hint">尚无已配对设备。</p>';
  }
  async function manage(op, device="", options=[]){
    if (busy && op==="status") return;
    if (busy) return companionToast("上次操作尚未完成，请稍后再试");
    busy = true;
    const controls = $$("#mobileOff button, #mobileHost, #mobileCheck");
    if (op!=="status") controls.forEach(c=>c.disabled=true);
    try {
      const params = {op,device,options};
      let network;
      if (op==="start" || op==="check") {
        $("#mobileError").textContent = "";
        network = await checkNetwork();
        if (op==="check" || !network) return;
        params.origin = network.origin;
      } else if (op==="local") {
        params.op = "start";
        params.mode = "local";
      }
      const r = await apiRaw("/api/settings/action",{method:"POST",headers:{"content-type":"application/json"},
        body:JSON.stringify({action:"mobile",params})});
      if (!r?.ok) throw new Error(r?.error||"桌宠未连接");
      if (root.open) render(r);
      if (network && !network.verified) result.textContent = "已使用手填地址，未能自动核实私网转发。请确认仅启用了 Tailscale Serve。";
      $("#mobileError").textContent = "";
      if (op==="permissions") companionToast("手机授权已更新");
    } catch(e){ $("#mobileError").textContent = e.message; }
    finally {
      if (op!=="status") controls.forEach(c=>c.disabled=false);
      busy = false;
    }
  }
  root.addEventListener("click", e=>{
    const btn = e.target.closest("[data-mobile]");
    if (!btn) return;
    const row = btn.closest("[data-device]");
    const op = btn.dataset.mobile;
    if (op==="revoke" && !confirm("解除这台设备的授权并删除它的手机任务记录？电脑上的会话记录和已同步的聊天会保留。")) return;
    manage(op,row?.dataset.device,row?$$("input:checked",row).map(c=>c.value):[]);
  });
  root.addEventListener("toggle", ()=>{
    clearInterval(timer);
    if (!root.open) { clearCode(); return; }
    manage("status");
    timer = setInterval(()=>{
      if (!document.hidden && root.getClientRects().length && !$("#mobileOn").hidden) manage("status");
    },2200);
  });
})();
