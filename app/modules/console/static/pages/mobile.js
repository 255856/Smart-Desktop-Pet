"use strict";
(() => {
  const root = $("#mobileSetup");
  if (!root) return;
  const groups = {basic:"状态、天气、提醒、投喂和动作", sync:"双向同步电脑聊天（最近 20 条）",
    memory:"召回与新增长期记忆", mail:"查询联系人与邮件、发送邮件", desktop:"打开应用与桌面操作", notes:"读写手机便签",
    voice:"语音转文字", mirror:"同步 Live2D 画面与表情"};
  let timer, expiry, busy = false, fingerprint = "";
  $("#mobileCheck").onclick = async event=>{
    const button = event.currentTarget, result = $("#mobileNetwork");
    button.disabled = true;
    result.textContent = "正在检查电脑连接…";
    try {
      const info = await apiRaw("/api/mobile/network");
      result.textContent = info.message || "未获取到连接状态，请稍后重试。";
      if (info.origin && !$("#mobileOff").hidden && !$("#mobileHost").value.trim()) {
        $("#mobileHost").value = info.origin;
        result.textContent += " 已填入私网地址。";
      }
    } catch { result.textContent = "检查失败，请刷新控制台后重试。"; }
    finally { button.disabled = false; }
  };
  function clearCode(){
    $("#mobileCode").hidden = true;
    $("#mobileCode img").removeAttribute("src");
    $("#mobileCode code").textContent = "";
    clearTimeout(expiry);
  }
  function render(data){
    $("#mobileOn").hidden = !data.enabled;
    $("#mobileOff").hidden = !!data.enabled;
    if (!data.enabled) {
      clearCode();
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
      $("#mobileCode img").src = data.qr;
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
    $("#mobileDevices").innerHTML = data.devices.length ? '<p>开启双向同步后，手机能查看电脑最近的聊天，手机问答也会写入电脑聊天。更改授权会停止该设备正在执行的任务。</p>'+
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
    try {
      const r = await apiRaw("/api/settings/action",{method:"POST",headers:{"content-type":"application/json"},
        body:JSON.stringify({action:"mobile",params:{op,device,options,origin:$("#mobileHost").value.trim()}})});
      if (!r?.ok) throw new Error(r?.error||"桌宠未连接");
      if (root.open) render(r);
      $("#mobileError").textContent = "";
      if (op==="permissions") companionToast("手机授权已更新");
    } catch(e){ $("#mobileError").textContent = e.message; }
    finally { busy = false; }
  }
  root.addEventListener("click", e=>{
    const btn = e.target.closest("[data-mobile]");
    if (!btn) return;
    const row = btn.closest("[data-device]");
    const op = btn.dataset.mobile;
    if (op==="revoke" && !confirm("解除这台设备的授权并删除它的手机任务记录？已同步到电脑聊天的内容会保留。")) return;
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
