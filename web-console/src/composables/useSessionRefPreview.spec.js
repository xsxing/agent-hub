import { beforeEach, describe, expect, it, vi } from "vitest";
import { defineComponent, h, nextTick, ref } from "vue";
import { mount } from "@vue/test-utils";

vi.mock("../api/agent", () => ({
  previewSessionRefs: vi.fn(),
}));

import { previewSessionRefs } from "../api/agent";
import { useSessionRefPreview } from "./useSessionRefPreview";

function mountPreview(initialDraft = "") {
  const draft = ref(initialDraft);
  const sessionId = ref("s-1");
  const workspaceId = ref("w-1");
  const selections = ref({});
  let api = null;
  const Comp = defineComponent({
    setup() {
      api = useSessionRefPreview({
        agent: ref("chat"),
        draft,
        sessionId,
        workspaceId,
        selections,
      });
      return () => h("div", JSON.stringify(api.references.value));
    },
  });
  const wrapper = mount(Comp);
  return { wrapper, api, draft, selections, sessionId };
}

beforeEach(() => {
  vi.clearAllMocks();
  previewSessionRefs.mockResolvedValue({
    references: [
      {
        session_id: "s-2",
        title: "需求讨论",
        messages: [{ id: 5, role: "user", content: "选中的消息" }],
        chars: 5,
        tokens: 5,
        truncated: true,
      },
    ],
  });
});

describe("useSessionRefPreview", () => {
  it("does not call backend without session markers", async () => {
    const { api } = mountPreview("普通消息");
    await nextTick();
    expect(previewSessionRefs).not.toHaveBeenCalled();
    expect(api.references.value).toEqual([]);
  });

  it("loads preview with selected message ids and workspace for new sessions", async () => {
    const { api, draft, selections, sessionId } = mountPreview("");
    draft.value = "@session:s-2 请看";
    sessionId.value = "";
    selections.value = { "s-2": [5] };
    await nextTick();
    await nextTick();
    await Promise.resolve();
    await nextTick();
    expect(previewSessionRefs).toHaveBeenCalledWith("chat", {
      session_id: undefined,
      workspace_id: "w-1",
      session_refs: ["s-2"],
      session_ref_messages: { "s-2": [5] },
    });
    expect(api.references.value[0].truncated).toBe(true);
    expect(api.references.value[0].tokens).toBe(5);
  });

  it("exposes readable errors", async () => {
    previewSessionRefs.mockRejectedValue(new Error("引用无效"));
    const { api, draft } = mountPreview("");
    draft.value = "@session:bad";
    await nextTick();
    await nextTick();
    await Promise.resolve();
    await nextTick();
    expect(api.error.value).toBe("引用无效");
    expect(api.references.value).toEqual([]);
  });
});
