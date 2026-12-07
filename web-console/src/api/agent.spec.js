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
