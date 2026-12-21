import { describe, expect, it, vi } from "vitest";
import {
  citationAnchorId,
  enhanceCitationMarkers,
  handleCitationClick,
  jumpToCitation,
  normalizeCitations,
  splitCitationText,
} from "./citations";

describe("citations helpers", () => {
  it("normalizes citations, fills indexes and drops invalid entries", () => {
    const result = normalizeCitations([
      { filename: "a.md", heading_path: "退款", content: "内容", seq: 2, score: 0.81234 },
      null,
      { content: "无文件名", index: 3 },
      { filename: "", content: "" },
    ]);
    expect(result).toHaveLength(2);
    expect(result[0]).toMatchObject({
      index: 1,
      filename: "a.md",
      heading_path: "退款",
      seq: 2,
      content: "内容",
      score: 0.81234,
    });
    expect(result[1].index).toBe(3);
  });

  it("builds safe unique anchor ids", () => {
    expect(citationAnchorId("msg-12", 2)).toBe("citation-msg-12-2");
    expect(citationAnchorId("shared / 1!", 3)).toBe("citation-shared-1-3");
    expect(citationAnchorId("", 1)).toBe("citation-msg-1");
  });

  it("splits only valid citation markers", () => {
    const tokens = splitCitationText("答案 [1]、[2] 与 [9] 以及 [1]", [1, 2]);
    expect(tokens).toEqual([
      { type: "text", value: "答案 " },
      { type: "citation", value: "[1]", index: 1 },
      { type: "text", value: "、" },
      { type: "citation", value: "[2]", index: 2 },
      { type: "text", value: " 与 [9] 以及 " },
      { type: "citation", value: "[1]", index: 1 },
    ]);
  });

  it("keeps plain text when no citations are provided", () => {
    expect(splitCitationText("答案 [1]", [])).toEqual([
      { type: "text", value: "答案 [1]" },
    ]);
  });
});

describe("citation DOM enhancement and jump", () => {
  it("turns markers in text into links and skips code/pre/existing links", () => {
    const root = document.createElement("div");
    root.innerHTML =
      '<p>参见 [1] 与 [2]。</p><pre>[1]</pre><p><code>[1]</code> <a href="#x">[1]</a></p>';
    const citations = [
      { index: 1, filename: "a.md", content: "A" },
      { index: 2, filename: "b.md", content: "B" },
    ];
    const count = enhanceCitationMarkers(root, {
      citationKey: "msg-7",
      citations,
    });
    expect(count).toBe(2);
    const links = root.querySelectorAll("a.citation-link");
    expect(links).toHaveLength(2);
    expect(links[0].getAttribute("href")).toBe("#citation-msg-7-1");
    expect(links[0].textContent).toBe("[1]");
    expect(links[0].getAttribute("aria-label")).toBe("跳转到来源 1");
    expect(links[1].getAttribute("href")).toBe("#citation-msg-7-2");
    // 代码块与已有链接中的 [n] 不被改写
    expect(root.querySelector("pre").textContent).toBe("[1]");
    expect(root.querySelector("code").textContent).toBe("[1]");
    expect(root.querySelector('a[href="#x"]').getAttribute("href")).toBe("#x");
  });

  it("jumps to source anchor with scroll, focus and highlight", () => {
    document.body.innerHTML = '<li id="citation-msg-7-1" tabindex="-1">来源</li>';
    const target = document.getElementById("citation-msg-7-1");
    target.scrollIntoView = vi.fn();

    const result = jumpToCitation("citation-msg-7-1", document);
    expect(result).toBe(target);
    expect(target.scrollIntoView).toHaveBeenCalledWith({
      behavior: "smooth",
      block: "center",
    });
    expect(document.activeElement).toBe(target);
    expect(target.classList.contains("citation-highlight")).toBe(true);
    expect(jumpToCitation("missing", document)).toBeNull();
  });

  it("handles delegated clicks on citation links", () => {
    document.body.innerHTML =
      '<div id="root"><a class="citation-link" href="#citation-msg-7-2">[2]</a></div>' +
      '<li id="citation-msg-7-2" tabindex="-1">来源 2</li>';
    const anchor = document.querySelector("a.citation-link");
    const target = document.getElementById("citation-msg-7-2");
    target.scrollIntoView = vi.fn();
    const event = {
      target: anchor,
      preventDefault: vi.fn(),
    };
    expect(handleCitationClick(event, document)).toBe(true);
    expect(event.preventDefault).toHaveBeenCalled();
    expect(target.scrollIntoView).toHaveBeenCalled();
    expect(document.activeElement).toBe(target);
    expect(handleCitationClick({ target: document.body }, document)).toBe(false);
  });
});
