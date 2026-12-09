import { describe, expect, it } from "vitest";
import { buildChatBody } from "./agent";

describe("buildChatBody", () => {
  it("includes web_search only when a boolean is provided", () => {
    expect(buildChatBody("", "你好", { web_search: true })).toEqual({
      message: "你好",
      web_search: true,
    });
    expect(buildChatBody("", "你好", { web_search: false })).toEqual({
      message: "你好",
      web_search: false,
    });
    expect(buildChatBody("", "你好", { web_search: "true" })).toEqual({
      message: "你好",
    });
  });

  it("includes web_search_provider only when non-empty", () => {
    expect(
      buildChatBody("", "你好", { web_search_provider: "tavily" })
    ).toEqual({ message: "你好", web_search_provider: "tavily" });
    expect(
      buildChatBody("", "你好", { web_search_provider: "" })
    ).toEqual({ message: "你好" });
  });

  it("forwards file_refs when provided", () => {
    expect(
      buildChatBody("s-1", "看看这个文件", {
        file_refs: ["notes/interview-notes.md"],
      })
    ).toEqual({
      session_id: "s-1",
      message: "看看这个文件",
      file_refs: ["notes/interview-notes.md"],
    });
  });

  it("omits empty file_refs", () => {
    expect(buildChatBody("", "你好", { file_refs: [] })).toEqual({
      message: "你好",
    });
  });

  it("forwards session_refs when provided", () => {
    expect(
      buildChatBody("s-1", "参考这个会话", {
        session_refs: ["session-1"],
      })
    ).toEqual({
      session_id: "s-1",
      message: "参考这个会话",
      session_refs: ["session-1"],
    });
  });

  it("omits empty session_refs", () => {
    expect(buildChatBody("", "你好", { session_refs: [] })).toEqual({
      message: "你好",
    });
  });

  it("forwards display_message without changing the model message", () => {
    expect(
      buildChatBody("s-1", "怎么退款", {
        display_message: "/refund-policy 怎么退款",
      })
    ).toEqual({
      session_id: "s-1",
      message: "怎么退款",
      display_message: "/refund-policy 怎么退款",
    });
  });

  it("omits blank display_message", () => {
    expect(
      buildChatBody("", "你好", { display_message: "   " })
    ).toEqual({ message: "你好" });
  });

  it("keeps existing session and resource fields", () => {
    expect(
      buildChatBody("s-1", "你好", {
        skill_ids: ["skill-1"],
        kb_ids: ["kb-1"],
        web_search: true,
        workspace_id: "w-1",
      })
    ).toEqual({
      session_id: "s-1",
      message: "你好",
      skill_ids: ["skill-1"],
      kb_ids: ["kb-1"],
      web_search: true,
      workspace_id: "w-1",
    });
  });
});
