import test from "node:test";
import assert from "node:assert/strict";
import { extractImageRefs, isTrustedImageSrc, rewriteImageRefs, findSavedResume } from "./trustedImages.js";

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

test("isTrustedImageSrc only allows signed asset paths", () => {
  assert.equal(isTrustedImageSrc("/api/assets/abc"), true);
  assert.equal(isTrustedImageSrc("/api/assets/a.b-c"), true);
  assert.equal(isTrustedImageSrc("https://evil/x.png"), false);
  assert.equal(isTrustedImageSrc("data:image/png;base64,xx"), false);
  assert.equal(isTrustedImageSrc("/api/assets/../x"), false);
});

test("findSavedResume returns latest save_resume id", () => {
  const events = [
    { kind: "tool_result", tool_name: "save_resume", ok: true, meta: { data: { id: 1 } } },
    { kind: "tool_result", tool_name: "save_resume", ok: true, meta: { data: { id: 2, title: "B" } } },
  ];
  assert.deepEqual(findSavedResume(events), { id: "2", title: "B" });
});
