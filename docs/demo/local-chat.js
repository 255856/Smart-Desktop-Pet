/* 本地事件客户端；不持有模型配置，不执行工具或重提断开的请求。 */
(function (root) {
  "use strict";
  async function consumeEvents(response, onEvent) {
    if (!response.ok) throw new Error(`聊天连接失败（HTTP ${response.status}）`);
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let pending = "", sequence = 0, completed = false;
    function frame(value) {
      const data = value.split(/\r?\n/).filter(x => x.startsWith("data:")).map(x => x.slice(5).trimStart()).join("\n");
      if (!data) return;
      const event = JSON.parse(data);
      const seq = Number(event.payload && event.payload.seq);
      if (!Number.isInteger(seq) || seq <= sequence) return;
      sequence = seq;
      onEvent(event);
      if (event.kind === "completed") completed = true;
    }
    try {
      while (true) {
        const {value, done} = await reader.read();
        pending += done ? decoder.decode() : decoder.decode(value, {stream: true});
        if (pending.length > 4_000_000) throw new Error("聊天事件过大");
        let match;
        while ((match = /\r?\n\r?\n/.exec(pending))) {
          frame(pending.slice(0, match.index));
          pending = pending.slice(match.index + match[0].length);
        }
        if (done) break;
      }
      if (!completed) throw new Error("聊天连接已中断，已执行的操作不会自动重试");
    } finally {
      await reader.cancel().catch(() => {});
      reader.releaseLock();
    }
  }

  class LocalChatClient {
    constructor() {
      this.local = typeof location !== "undefined" && location.protocol === "http:" &&
        ["127.0.0.1", "localhost", "[::1]"].includes(location.hostname) && location.pathname.startsWith("/demo/");
      this.connected = false;
      this.runId = null;
      this.threadId = typeof crypto !== "undefined" ? crypto.randomUUID() : "";
      try { localStorage.removeItem("llm_cfg"); } catch (_) {}
    }
    async state() {
      const response = await fetch("/api/chat/state", {cache: "no-store"});
      if (!response.ok) throw new Error("桌宠未连接，请先启动桌宠和控制台");
      const result = await response.json();
      this.connected = true;
      return result.state;
    }
    async chat(text, onEvent) {
      if (!this.local) throw new Error("请在本地控制台 /demo/ 打开联网聊天");
      this.abort = new AbortController();
      try {
        const response = await fetch("/api/chat/runs", {
          method: "POST", headers: {"Content-Type": "application/json"},
          body: JSON.stringify({thread_id: this.threadId, request_id: crypto.randomUUID(), text}),
          signal: this.abort.signal,
        });
        if (!response.ok) throw new Error(`桌宠聊天尚未就绪（HTTP ${response.status}）`);
        this.runId = (await response.json()).run_id;
        if (this.abort.signal.aborted) { await this.cancel(); return; }
        const stream = await fetch(`/api/chat/runs/${encodeURIComponent(this.runId)}/stream`, {signal: this.abort.signal});
        await consumeEvents(stream, onEvent);
      } finally {
        if (this.runId) await this.cancel();
        this.runId = null;
      }
    }
    async cancel() {
      if (this.abort) this.abort.abort();
      if (this.runId) await fetch(`/api/chat/runs/${encodeURIComponent(this.runId)}/cancel`,
        {method: "POST", keepalive: true}).catch(() => {});
    }
  }
  if (typeof module !== "undefined") module.exports = {consumeEvents, LocalChatClient};
  else { root.LocalChatClient = LocalChatClient; root.localChat = new LocalChatClient(); }
})(typeof window !== "undefined" ? window : globalThis);
