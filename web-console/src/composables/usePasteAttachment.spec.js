import { beforeEach, describe, expect, it, vi } from "vitest";
import { ref } from "vue";

vi.mock("../api/agent", () => ({
  createAgentSession: vi.fn(),
}));

vi.mock("../api/workspaces", () => ({
  listWorkspaceFiles: vi.fn(),
  uploadWorkspaceFiles: vi.fn(),
}));

import { createAgentSession } from "../api/agent";
import { listWorkspaceFiles, uploadWorkspaceFiles } from "../api/workspaces";
import { extractFileRefs } from "../fileMention";
import {
  PASTE_MAX_BYTES,
  attachmentTitle,
  looksLikeMarkdown,
  shouldPasteAsAttachment,
  uniqueAttachmentName,
  usePasteAttachment,
} from "./usePasteAttachment";

function pasteEvent(text, { start = 0, end = 0 } = {}) {
  return {
    clipboardData: {
      getData: (type) => (type === "text/plain" ? text : ""),
    },
    target: { selectionStart: start, selectionEnd: end },
    preventDefault: vi.fn(),
  };
}

function setup({ sessionId = "", workspaceId = "w-1" } = {}) {
  const sid = ref(sessionId);
  const draft = ref("");
  const textareaEl = { focus: vi.fn(), setSelectionRange: vi.fn() };
  const adoptSession = vi.fn((id) => {
    sid.value = id;
  });
  const paste = usePasteAttachment({
    agent: "chat",
    workspaceId,
    sessionId: sid,
    draft,
    textarea: ref(textareaEl),
    adoptSession,
  });
  return { sessionId: sid, draft, textareaEl, adoptSession, paste };
}

beforeEach(() => {
  vi.clearAllMocks();
  listWorkspaceFiles.mockResolvedValue({ entries: [] });
  uploadWorkspaceFiles.mockResolvedValue({ success: true });
});

describe("paste thresholds", () => {
  it("treats 1,000 characters or 20 lines as attachments", () => {
    expect(shouldPasteAsAttachment("a".repeat(999))).toBe(false);
    expect(shouldPasteAsAttachment("a".repeat(1000))).toBe(true);
    expect(shouldPasteAsAttachment("a\n".repeat(19) + "a")).toBe(true);
    expect(shouldPasteAsAttachment("a\n".repeat(18) + "a")).toBe(false);
  });

  it("detects Markdown headings, code fences, lists and tables", () => {
    expect(looksLikeMarkdown("# 标题\n正文")).toBe(true);
    expect(looksLikeMarkdown("```js\nconst x = 1\n```")).toBe(true);
    expect(looksLikeMarkdown("- 第一项\n- 第二项")).toBe(true);
    expect(looksLikeMarkdown("| a | b |\n| --- | --- |\n| 1 | 2 |")).toBe(true);
    expect(looksLikeMarkdown("普通文本\n没有标记")).toBe(false);
  });

  it("derives a user-facing title and avoids duplicate names", () => {
    expect(attachmentTitle("# 标题\n正文")).toBe("标题");
    expect(attachmentTitle("普通文本\n第二行")).toBe("普通文本");
    expect(attachmentTitle("")).toBe("文档");
    expect(uniqueAttachmentName([{ name: "标题.md" }], "标题", "md")).toBe(
      "标题 (2).md"
    );
    expect(uniqueAttachmentName([], "标题", "txt")).toBe("标题.txt");
    expect(uniqueAttachmentName([], "a/b:c", "txt")).toBe("a_b_c.txt");
  });
});

describe("usePasteAttachment", () => {
  it("leaves short pastes inline", async () => {
    const { draft, paste } = setup({ sessionId: "s-1" });
    const event = pasteEvent("短文本", { start: 0, end: 0 });

    const handled = await paste.handlePaste(event);

    expect(handled).toBe(false);
    expect(event.preventDefault).not.toHaveBeenCalled();
    expect(createAgentSession).not.toHaveBeenCalled();
    expect(uploadWorkspaceFiles).not.toHaveBeenCalled();
    expect(draft.value).toBe("");
  });

  it("uploads a large paste, inserts the @path and keeps the raw text out of the draft", async () => {
    const text = `# 测试标题\n\n${"内容\n".repeat(200)}`;
    listWorkspaceFiles.mockResolvedValue({
      entries: [{ name: "测试标题.md" }],
    });
    const { draft, paste } = setup({ sessionId: "s-1" });
    draft.value = "请总结：";
    const event = pasteEvent(text, { start: draft.value.length, end: draft.value.length });

    const handled = await paste.handlePaste(event);

    expect(handled).toBe(true);
    expect(event.preventDefault).toHaveBeenCalled();
    expect(createAgentSession).not.toHaveBeenCalled();
    expect(listWorkspaceFiles).toHaveBeenCalledWith("w-1", "pasted/s-1", {
      sessionId: "s-1",
    });
    expect(uploadWorkspaceFiles).toHaveBeenCalledTimes(1);
    const [wsId, dir, files, options] = uploadWorkspaceFiles.mock.calls[0];
    expect(wsId).toBe("w-1");
    expect(dir).toBe("pasted/s-1");
    expect(files[0].name).toBe("测试标题 (2).md");
    expect(options).toEqual({ sessionId: "s-1" });

    expect(paste.attachments.value).toEqual([
      { path: "pasted/s-1/测试标题 (2).md", title: "测试标题 (2)" },
    ]);
    // 输入框不插入内部路径；展示文本由发送时的 display_message 构造。
    expect(draft.value).toBe("请总结：");
    expect(paste.buildDisplayMessage(draft.value)).toContain(
      '@"pasted/s-1/测试标题 (2).md"'
    );
  });

  it("uses the Markdown extension and the heading title", async () => {
    const text = `# 标题\n\n${"内容\n".repeat(200)}`;
    const { draft, paste } = setup({ sessionId: "s-1" });

    await paste.handlePaste(pasteEvent(text));

    const files = uploadWorkspaceFiles.mock.calls[0][2];
    expect(files[0].name).toBe("标题.md");
    expect(paste.attachments.value.map((item) => item.path)).toEqual([
      "pasted/s-1/标题.md",
    ]);
    expect(draft.value).toBe("");
  });

  it("rejects content over 64 KiB with a readable error and no upload", async () => {
    const { draft, paste } = setup({ sessionId: "s-1" });
    const event = pasteEvent("a".repeat(PASTE_MAX_BYTES + 1));

    const handled = await paste.handlePaste(event);

    expect(handled).toBe(true);
    expect(event.preventDefault).toHaveBeenCalled();
    expect(paste.error.value).toContain("64 KiB");
    expect(uploadWorkspaceFiles).not.toHaveBeenCalled();
    expect(draft.value).toBe("");
  });

  it("generates a draft session id when none is current", async () => {
    const { sessionId, draft, paste } = setup({ sessionId: "" });

    await paste.handlePaste(pasteEvent("a".repeat(1000)));

    const draftId = paste.draftSessionId.value;
    expect(draftId).toMatch(/^[0-9a-f-]{36}$/);
    expect(sessionId.value).toBe("");
    expect(createAgentSession).not.toHaveBeenCalled();
    expect(listWorkspaceFiles).toHaveBeenCalledWith("w-1", `pasted/${draftId}`, {
      sessionId: draftId,
    });
    expect(uploadWorkspaceFiles.mock.calls[0][1]).toBe(`pasted/${draftId}`);
    expect(uploadWorkspaceFiles.mock.calls[0][3]).toEqual({
      sessionId: draftId,
    });
    expect(draft.value).toBe("");
  });

  it("reset() discards an in-flight upload and the draft session id", async () => {
    let finishUpload;
    uploadWorkspaceFiles.mockReturnValue(
      new Promise((resolve) => {
        finishUpload = resolve;
      })
    );
    const { paste } = setup({ sessionId: "" });

    const uploading = paste.handlePaste(pasteEvent("a".repeat(1000)));
    await vi.waitFor(() => {
      expect(uploadWorkspaceFiles).toHaveBeenCalledTimes(1);
    });
    const draftId = paste.draftSessionId.value;
    expect(draftId).toBeTruthy();

    paste.reset();
    finishUpload({ success: true });
    await uploading;

    expect(paste.attachments.value).toEqual([]);
    expect(paste.draftSessionId.value).toBe("");
    expect(paste.pending.value).toBe(false);
    expect(paste.error.value).toBe("");
  });

  it("surfaces upload failures and does not insert a reference", async () => {
    uploadWorkspaceFiles.mockRejectedValue(new Error("配额超限"));
    const { paste, draft } = setup({ sessionId: "s-1" });

    await paste.handlePaste(pasteEvent("a".repeat(1000)));

    expect(paste.error.value).toBe("配额超限");
    expect(draft.value).toBe("");
    expect(paste.pending.value).toBe(false);
  });

  it("falls back to the first line title when the attachment directory cannot be listed", async () => {
    listWorkspaceFiles.mockRejectedValue(new Error("not found"));
    const { paste } = setup({ sessionId: "s-1" });

    await paste.handlePaste(pasteEvent(`测试文档\n${"a".repeat(1000)}`));

    expect(uploadWorkspaceFiles.mock.calls[0][2][0].name).toBe("测试文档.txt");
  });

  it("requires a workspace when there is no current session", async () => {
    const { paste, draft } = setup({ sessionId: "", workspaceId: "" });

    await paste.handlePaste(pasteEvent("a".repeat(1000)));

    expect(paste.error.value).toContain("工作区尚未加载完成");
    expect(createAgentSession).not.toHaveBeenCalled();
    expect(uploadWorkspaceFiles).not.toHaveBeenCalled();
    expect(draft.value).toBe("");
  });
});
