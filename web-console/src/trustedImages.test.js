import test from "node:test";
import assert from "node:assert/strict";
import {
  UNAVAILABLE_IMAGE_TEXT,
  eventsForRun,
  extractImageRefs,
  isTrustedImageSrc,
  rewriteImageRefs,
  findSavedResume,
} from "./trustedImages.js";

test("extractImageRefs keeps workspace and asset refs", () => {
  const text = "a ![x](workspace:/a.png) b ![y](asset://abc) c ![z](https://e/x.png)";
  assert.deepEqual(extractImageRefs(text), ["workspace:/a.png", "asset://abc"]);
});

test("rewriteImageRefs replaces trusted urls and degrades missing ones", () => {
  assert.equal(
    rewriteImageRefs("![x](workspace:/a.png) ![y](asset://abc)", {
      "workspace:/a.png": "/api/assets/t1",
    }),
    "![x](/api/assets/t1) y"
  );
});

test("rewriteImageRefs degrades untrusted and unsigned images to alt text", () => {
  const text = [
    "![ext](https://evil/x.png)",
    "![data](data:image/png;base64,xx)",
    "![rel](charts/a.png)",
    "![unsigned](workspace:/a.png)",
    "![ph](asset://abc)",
  ].join(" ");
  assert.equal(
    rewriteImageRefs(text, { "asset://abc": "/api/assets/t1" }),
    "ext data rel unsigned ![ph](/api/assets/t1)"
  );
});

test("rewriteImageRefs uses placeholder for untrusted images without alt", () => {
  assert.equal(
    rewriteImageRefs("![](https://evil/x.png)"),
    UNAVAILABLE_IMAGE_TEXT
  );
});

test("extractImageRefs ignores fenced and inline code examples", () => {
  const text = [
    "![real](workspace:/a.png)",
    "```md",
    "![code](workspace:/b.png)",
    "```",
    "`![inline](asset://abc)`",
  ].join("\n");
  assert.deepEqual(extractImageRefs(text), ["workspace:/a.png"]);
});

test("rewriteImageRefs leaves code segments untouched", () => {
  const text = [
    "![real](workspace:/a.png)",
    "```md",
    "![code](https://evil/x.png)",
    "```",
    "`![inline](data:image/png;base64,xx)`",
  ].join("\n");
  assert.equal(
    rewriteImageRefs(text, { "workspace:/a.png": "/api/assets/t1" }),
    [
      "![real](/api/assets/t1)",
      "```md",
      "![code](https://evil/x.png)",
      "```",
      "`![inline](data:image/png;base64,xx)`",
    ].join("\n")
  );
});

test("eventsForRun filters by run_id and passes through empty runId", () => {
  const events = [
    { id: 1, run_id: "r1" },
    { id: 2, run_id: "r2" },
    { id: 3, run_id: "r1" },
  ];
  assert.deepEqual(eventsForRun(events, "r1"), [events[0], events[2]]);
  assert.deepEqual(eventsForRun(events, ""), events);
  assert.deepEqual(eventsForRun(null, "r1"), []);
});

test("isTrustedImageSrc only allows signed asset paths", () => {
  assert.equal(isTrustedImageSrc("/api/assets/abc"), true);
  assert.equal(isTrustedImageSrc("/api/assets/a.b-c"), true);
  assert.equal(isTrustedImageSrc("https://evil/x.png"), false);
  assert.equal(isTrustedImageSrc("data:image/png;base64,xx"), false);
  assert.equal(isTrustedImageSrc("/api/assets/../x"), false);
  assert.equal(isTrustedImageSrc("/api/assets/.."), false);
  assert.equal(isTrustedImageSrc("/api/assets/."), false);
});

test("findSavedResume returns latest save_resume id", () => {
  const events = [
    { kind: "tool_result", tool_name: "save_resume", ok: true, meta: { data: { id: 1 } } },
    { kind: "tool_result", tool_name: "save_resume", ok: true, meta: { data: { id: 2, title: "B" } } },
  ];
  assert.deepEqual(findSavedResume(events), { id: "2", title: "B" });
});
