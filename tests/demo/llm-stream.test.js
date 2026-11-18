const { test } = require("node:test");
const assert = require("node:assert/strict");
const { consumeEvents, LocalChatClient } = require("../../docs/demo/local-chat.js");

function response(bytes) {
  return {ok: true, body: new ReadableStream({start(c) { for (const b of bytes) c.enqueue(b); c.close(); }})};
}
function sse(kind, seq, text) { return "data: " + JSON.stringify({kind, run_id: "one", payload: {seq, text}}) + "\r\n\r\n"; }

test("逐字节 Unicode 分帧、重复序号和工具/确认事件透传", async () => {
  const wire = sse("text",1,"你好🐟") + sse("text",1,"重复") + sse("confirmation",2) + sse("tool",3) + sse("completed",4);
  const bytes = [...new TextEncoder().encode(wire)].map(x => Uint8Array.of(x));
  const events = [];
  await consumeEvents(response(bytes), e => events.push(e));
  assert.deepEqual(events.map(e => e.kind), ["text","confirmation","tool","completed"]);
  assert.equal(events[0].payload.text,"你好🐟");
});

test("完成前交付首块，断流报错且保留已接收文本", async () => {
  let release;
  const gate = new Promise(r => release = r);
  const events = [];
  const body = new ReadableStream({async start(c) {
    c.enqueue(new TextEncoder().encode(sse("text",1,"先到")));
    await gate; c.close();
  }});
  const consumed = consumeEvents({ok:true,body},e => { events.push(e); release(); });
  await assert.rejects(consumed,/中断/);
  assert.equal(events[0].payload.text,"先到");
});

test("联网提交只含消息和标识，失败后不重提、不执行浏览器工具", async () => {
  const saved = global.fetch, calls = [];
  global.fetch = async (url, options) => {
    calls.push([url,options]);
    if (url === "/api/chat/runs") return {ok:true,json:async()=>({run_id:"one"})};
    if (url.endsWith("/stream")) return response([new TextEncoder().encode(sse("text",1,"部分"))]);
    return {ok:true};
  };
  try {
    const client = new LocalChatClient(); client.local = true;
    await assert.rejects(client.chat("你好",()=>{}),/中断/);
    const submissions = calls.filter(x=>x[0] === "/api/chat/runs");
    assert.equal(submissions.length,1);
    assert.deepEqual(Object.keys(JSON.parse(submissions[0][1].body)).sort(),["request_id","text","thread_id"]);
    assert.ok(calls.some(x=>x[0].endsWith("/cancel")));
  } finally { global.fetch = saved; }
});
