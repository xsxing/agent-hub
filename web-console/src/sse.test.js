import test from "node:test";
import assert from "node:assert/strict";

import { SseParser, parseSseFrame } from "./sse.js";

test("parseSseFrame: 解析 event/data，缺省事件名为 message", () => {
  const event = parseSseFrame('event: delta\ndata: {"agent":"chat","text":"你"}');
  assert.equal(event.event, "delta");
  assert.equal(event.parseError, null);
  assert.deepEqual(event.data, { agent: "chat", text: "你" });

  const fallback = parseSseFrame('data: {"ok":true}');
  assert.equal(fallback.event, "message");
  assert.deepEqual(fallback.data, { ok: true });
});

test("parseSseFrame: 多行 data 用换行拼接后整体解析", () => {
  const event = parseSseFrame(
    'event: done\ndata: {"run_id": "r-1",\ndata:  "status": "completed"}'
  );
  assert.equal(event.raw, '{"run_id": "r-1",\n "status": "completed"}');
  assert.deepEqual(event.data, { run_id: "r-1", status: "completed" });
});

test("parseSseFrame: 忽略注释/心跳行与空帧", () => {
  assert.equal(parseSseFrame(": ping"), null);
  assert.equal(parseSseFrame("event: ping\n: keep-alive"), null);
  assert.equal(parseSseFrame("   "), null);

  const event = parseSseFrame(': ping\ndata: {"text":"hi"}');
  assert.deepEqual(event.data, { text: "hi" });
});

test("parseSseFrame: 坏 JSON 返回可读错误而不抛异常", () => {
  const event = parseSseFrame("event: delta\ndata: {oops");
  assert.equal(event.event, "delta");
  assert.equal(event.data, null);
  assert.ok(event.parseError instanceof Error);
  assert.match(event.parseError.message, /无法解析 SSE data/);
});

test("SseParser: 一次喂入多帧", () => {
  const parser = new SseParser();
  const events = parser.feed(
    'event: delta\ndata: {"text":"a"}\n\n' +
      'event: tool_status\ndata: {"tool":"search","phase":"start"}\n\n'
  );
  assert.equal(events.length, 2);
  assert.deepEqual(events[0].data, { text: "a" });
  assert.deepEqual(events[1].data, { tool: "search", phase: "start" });
});

test("SseParser: 跨 chunk 边界（分隔符、字段、JSON 都被截断）", () => {
  const parser = new SseParser();
  const chunks = [
    'event: del',
    'ta\ndata: {"text":"你',
    '好"}\n',
    '\nevent: done\ndata: {"status":"com',
    'pleted","reply":"你好"}\n\n',
  ];
  const events = [];
  for (const chunk of chunks) events.push(...parser.feed(chunk));
  assert.equal(events.length, 2);
  assert.equal(events[0].event, "delta");
  assert.deepEqual(events[0].data, { text: "你好" });
  assert.equal(events[1].event, "done");
  assert.deepEqual(events[1].data, { status: "completed", reply: "你好" });
});

test("SseParser: 兼容 CRLF 分隔符（跨 chunk 的 \\r\\n\\r\\n）", () => {
  const parser = new SseParser();
  const events = [];
  events.push(...parser.feed('event: delta\r\ndata: {"text":"a"}\r'));
  assert.equal(events.length, 0);
  events.push(...parser.feed('\n\r\ndata: {"text":"b"}\r\n\r\n'));
  assert.equal(events.length, 2);
  assert.deepEqual(events[0].data, { text: "a" });
  assert.deepEqual(events[1].data, { text: "b" });
});

test("SseParser: flush 处理没有结尾空行的残留帧", () => {
  const parser = new SseParser();
  assert.equal(parser.feed('event: error\ndata: {"message":"boom"}').length, 0);
  const events = parser.flush();
  assert.equal(events.length, 1);
  assert.deepEqual(events[0].data, { message: "boom" });
  assert.deepEqual(parser.flush(), []);
});
