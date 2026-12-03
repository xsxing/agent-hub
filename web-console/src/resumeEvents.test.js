import test from "node:test";
import assert from "node:assert/strict";
import {
  EVENTS_PAGE_LIMIT,
  fetchAllEvents,
  insertAtSelection,
  maxEventId,
} from "./resumeEvents.js";

function events(from, to) {
  return Array.from({ length: to - from + 1 }, (_, i) => ({ id: from + i }));
}

test("fetchAllEvents stops at a short page", async () => {
  const calls = [];
  const all = await fetchAllEvents({
    fetchPage: async (cursor, limit) => {
      calls.push([cursor, limit]);
      return events(1, 2);
    },
    isStale: () => false,
  });
  assert.equal(all.length, 2);
  assert.deepEqual(calls, [[0, EVENTS_PAGE_LIMIT]]);
});

test("fetchAllEvents paginates past a full page and stops at a short page", async () => {
  const calls = [];
  const all = await fetchAllEvents({
    fetchPage: async (cursor, limit) => {
      calls.push(cursor);
      if (cursor === 0) return events(1, limit);
      return events(limit + 1, limit + 2);
    },
    isStale: () => false,
  });
  assert.equal(all.length, EVENTS_PAGE_LIMIT + 2);
  assert.deepEqual(calls, [0, EVENTS_PAGE_LIMIT]);
});

test("fetchAllEvents stops when the page id does not advance", async () => {
  let calls = 0;
  const all = await fetchAllEvents({
    fetchPage: async () => {
      calls += 1;
      return events(1, 3);
    },
    isStale: () => false,
    pageLimit: 3,
    afterId: 10,
  });
  assert.equal(calls, 1);
  assert.equal(all.length, 3);
});

test("fetchAllEvents returns null when the session becomes stale", async () => {
  let stale = false;
  const all = await fetchAllEvents({
    fetchPage: async () => {
      stale = true;
      return events(1, 2);
    },
    isStale: () => stale,
  });
  assert.equal(all, null);
});

test("maxEventId returns the floor for empty/invalid events", () => {
  assert.equal(maxEventId([], 7), 7);
  assert.equal(maxEventId(null, 3), 3);
  assert.equal(maxEventId([{ id: 2 }, { id: 9 }, { id: "nope" }], 4), 9);
});

test("insertAtSelection replaces a selection", () => {
  const result = insertAtSelection("hello world", 6, 11, "there");
  assert.deepEqual(result, { text: "hello there", cursor: 11 });
});

test("insertAtSelection appends when selection is invalid", () => {
  assert.deepEqual(insertAtSelection("", null, null, "x"), { text: "x", cursor: 1 });
  assert.deepEqual(insertAtSelection("abc", null, null, "x"), {
    text: "abc\nx",
    cursor: 5,
  });
});
