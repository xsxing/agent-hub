import { describe, expect, it } from "vitest";
import { insertAtOffset, splitMarkdownSections } from "./resumeMarkdown";

describe("splitMarkdownSections", () => {
  it("returns one section per heading and keeps source offsets", () => {
    const text = "# 张三\n\n联系方式\n\n## 经历\n\n项目 A";
    const sections = splitMarkdownSections(text);

    expect(sections.map((s) => s.text)).toEqual([
      "# 张三\n\n联系方式\n\n",
      "## 经历\n\n项目 A",
    ]);
    expect(sections[0].start).toBe(0);
    expect(sections[1].start).toBe(text.indexOf("## 经历"));
  });

  it("splits Chinese section labels such as 【工作经历】", () => {
    const text = "【个人信息】张三\n\n【工作经历】公司 A\n\n【技能】Go";
    const sections = splitMarkdownSections(text);

    expect(sections.map((s) => s.text)).toEqual([
      "【个人信息】张三\n\n",
      "【工作经历】公司 A\n\n",
      "【技能】Go",
    ]);
  });

  it("does not split headings inside fenced code blocks", () => {
    const text = "# 标题\n\n```md\n# 不是标题\n```\n\n## 章节";
    const sections = splitMarkdownSections(text);

    expect(sections).toHaveLength(2);
    expect(sections[1].text.startsWith("## 章节")).toBe(true);
  });

  it("returns empty for empty input", () => {
    expect(splitMarkdownSections("")).toEqual([]);
  });
});

describe("insertAtOffset", () => {
  it("adds blank-line spacing around the inserted image", () => {
    const text = "# 标题\n\n正文";
    const offset = text.indexOf("正文");

    expect(insertAtOffset(text, offset, "![图](asset://1)")).toBe(
      "# 标题\n\n![图](asset://1)\n\n正文"
    );
  });

  it("appends at the end with a trailing newline", () => {
    expect(insertAtOffset("# 标题", 99, "![图](asset://1)")).toBe(
      "# 标题\n\n![图](asset://1)\n"
    );
  });

  it("handles an empty resume", () => {
    expect(insertAtOffset("", 0, "![图](asset://1)")).toBe("![图](asset://1)\n");
  });
});
