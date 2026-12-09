import { describe, expect, it } from "vitest";
import {
  extractFileRefs,
  extractSessionRefs,
  findMention,
  insertMention,
  scanSessionMentions,
  splitMentionSegments,
} from "./fileMention";

describe("findMention", () => {
  it("detects a mention at the start of the text", () => {
    expect(findMention("@doc", 4)).toEqual({
      start: 0,
      end: 4,
      query: "doc",
    });
  });

  it("detects a mention in the middle after whitespace", () => {
    const value = "please read @docs/spec.md";
    expect(findMention(value, value.length)).toEqual({
      start: 12,
      end: value.length,
      query: "docs/spec.md",
    });
  });

  it("returns an empty query right after typing @", () => {
    expect(findMention("hello @", 7)).toEqual({ start: 6, end: 7, query: "" });
  });

  it("does not treat an email as a mention", () => {
    const value = "write to a@b.com";
    expect(findMention(value, value.length)).toBeNull();
  });

  it("returns null once whitespace follows the @", () => {
    const value = "look at @file name";
    expect(findMention(value, value.length)).toBeNull();
  });

  it("only looks before the cursor", () => {
    expect(findMention("hello @doc world", 6)).toBeNull();
  });

  it("ignores a @ that is not preceded by whitespace or start", () => {
    const value = "x@file";
    expect(findMention(value, value.length)).toBeNull();
  });
});

describe("insertMention", () => {
  it("replaces the range with an unquoted token and trailing space", () => {
    const result = insertMention("read @do now", { start: 5, end: 8 }, "docs/a.md");
    expect(result.value).toBe("read @docs/a.md  now");
    expect(result.cursor).toBe("read @docs/a.md ".length);
  });

  it("quotes paths containing whitespace", () => {
    const result = insertMention("see @no", { start: 4, end: 7 }, "my notes/a b.md");
    expect(result.value).toBe('see @"my notes/a b.md" ');
    expect(result.cursor).toBe(result.value.length);
  });

  it("appends at the end when no range is given", () => {
    const result = insertMention("hello", null, "a.md");
    expect(result.value).toBe("hello@a.md ");
  });
});

describe("extractFileRefs", () => {
  it("extracts unquoted and quoted paths, preserving order", () => {
    const value = 'see @docs/spec.md and @"my notes/a b.md" then @docs/spec.md';
    expect(extractFileRefs(value)).toEqual([
      "docs/spec.md",
      "my notes/a b.md",
    ]);
  });

  it("dedupes while preserving first occurrence order", () => {
    expect(extractFileRefs("@b.md @a.md @b.md")).toEqual(["b.md", "a.md"]);
  });

  it("ignores emails", () => {
    expect(extractFileRefs("mail a@b.com please")).toEqual([]);
  });

  it("requires start or whitespace before @", () => {
    expect(extractFileRefs("x@file.md")).toEqual([]);
  });

  it("does not treat a session reference as a file", () => {
    expect(extractFileRefs("@session:abc-123 @docs/a.md")).toEqual([
      "docs/a.md",
    ]);
  });
});

describe("session mentions", () => {
  it("scans @session:<id> at start and after whitespace", () => {
    expect(scanSessionMentions("@session:abc-123 please")).toEqual([
      {
        start: 0,
        end: "@session:abc-123".length,
        id: "abc-123",
        text: "@session:abc-123",
      },
    ]);
    const value = "参考 @session:def-456 回答";
    expect(scanSessionMentions(value)[0].id).toBe("def-456");
  });

  it("does not scan emails or non-whitespace prefixes", () => {
    expect(scanSessionMentions("a@session:x")).toEqual([]);
  });

  it("extracts and dedupes session ids while ignoring files", () => {
    expect(
      extractSessionRefs("@session:b @docs/a.md @session:a @session:b")
    ).toEqual(["b", "a"]);
  });

  it("leaves session markers as text in file segmentation", () => {
    expect(splitMentionSegments("参考 @session:abc-123 回答")).toEqual([
      { type: "text", text: "参考 @session:abc-123 回答" },
    ]);
  });
});

describe("splitMentionSegments", () => {
  it("splits text and file tokens", () => {
    expect(splitMentionSegments("read @a.md now")).toEqual([
      { type: "text", text: "read " },
      { type: "file", path: "a.md", text: "@a.md" },
      { type: "text", text: " now" },
    ]);
  });

  it("supports quoted paths containing spaces", () => {
    expect(splitMentionSegments('@"my notes/a b.md"')).toEqual([
      {
        type: "file",
        path: "my notes/a b.md",
        text: '@"my notes/a b.md"',
      },
    ]);
  });

  it("returns a single text segment when there is no mention", () => {
    expect(splitMentionSegments("plain a@b.com text")).toEqual([
      { type: "text", text: "plain a@b.com text" },
    ]);
  });

  it("returns no segments for empty input", () => {
    expect(splitMentionSegments("")).toEqual([]);
  });
});
