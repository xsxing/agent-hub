import { afterEach, describe, expect, it, vi } from "vitest";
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

  it("forwards trusted image_attachments and drops invalid entries", () => {
    const body = buildChatBody("s-1", "看图", {
      image_attachments: [
        { asset_id: "asset-1", detail: "high", url: "http://evil" },
        { asset_token: "tok", detail: "medium" },
        { url: "http://evil/x.png" },
        null,
      ],
    });
    expect(body.image_attachments).toEqual([
      { asset_id: "asset-1", detail: "high" },
      { asset_token: "tok" },
    ]);
    expect(body).not.toHaveProperty("image_attachments.0.url");
  });

  it("omits empty or invalid image_attachments", () => {
    expect(buildChatBody("", "hi", { image_attachments: [] })).toEqual({
      message: "hi",
    });
    expect(buildChatBody("", "hi", { image_attachments: [{ url: "x" }] })).toEqual({
      message: "hi",
    });
  });

  it("forwards structured output options", () => {
    const schema = { type: "object", properties: { name: { type: "string" } } };
    expect(
      buildChatBody("s-1", "输出 JSON", {
        response_schema: schema,
        structured_retries: 2,
      })
    ).toEqual({
      session_id: "s-1",
      message: "输出 JSON",
      response_schema: schema,
      structured_retries: 2,
    });
  });
});

describe("session experience API helpers", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("builds search query parameters and encodings", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      text: async () => JSON.stringify({ items: [], total: 0 }),
    });
    vi.stubGlobal("fetch", fetchMock);
    const { searchSessions } = await import("./agent");

    await searchSessions({
      q: "退款政策",
      workspace_id: "w 1",
      agent: "chat",
      limit: 10,
      offset: 20,
    });

    const url = fetchMock.mock.calls[0][0];
    expect(url).toBe(
      "/api/sessions/search?q=%E9%80%80%E6%AC%BE%E6%94%BF%E7%AD%96&workspace_id=w+1&agent=chat&limit=10&offset=20"
    );
    vi.unstubAllGlobals();
  });

  it("downloads session exports and fetches public shared transcripts without auth", async () => {
    const blob = new Blob(["# title"], { type: "text/markdown" });
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        headers: { get: () => 'attachment; filename="session.md"' },
        blob: async () => blob,
      })
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        text: async () => JSON.stringify({ messages: [] }),
      });
    vi.stubGlobal("fetch", fetchMock);
    const { exportSession, getSharedSession, createShareLink } = await import(
      "./agent"
    );

    const exported = await exportSession("chat", "s/1", "md");
    expect(fetchMock.mock.calls[0][0]).toBe(
      "/api/agents/chat/chat/s%2F1/export?format=md"
    );
    expect(exported).toEqual({ blob, filename: "session.md" });

    const shared = await getSharedSession("tok/1");
    expect(fetchMock.mock.calls[1][0]).toBe("/api/shared/sessions/tok%2F1");
    expect(fetchMock.mock.calls[1][1].headers).toEqual({});
    expect(shared).toEqual({ messages: [] });

    fetchMock.mockResolvedValueOnce({
      ok: true,
      status: 200,
      text: async () => JSON.stringify({ id: 1, token: "t", url: "/shared/t" }),
    });
    await createShareLink("chat", "s1", 24);
    expect(fetchMock.mock.calls[2][1].method).toBe("POST");
    expect(JSON.parse(fetchMock.mock.calls[2][1].body)).toEqual({
      expires_in_hours: 24,
    });
    vi.unstubAllGlobals();
  });
});
