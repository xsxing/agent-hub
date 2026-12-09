import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../api", () => ({
  request: vi.fn(() =>
    Promise.resolve({
      query: "",
      chunks: [],
      retrieval: {
        mode: "hybrid",
        rerank: "disabled",
        score_kind: "rrf",
        exhaustive: false,
        candidates: 0,
      },
    })
  ),
  requestForm: vi.fn(),
}));

import { request } from "../api";
import { searchKnowledge } from "./knowledge";

describe("searchKnowledge", () => {
  beforeEach(() => {
    request.mockClear();
  });

  it("sends candidate_limit with defaults", async () => {
    await searchKnowledge({ kbIds: ["kb-1"], query: "退款政策" });
    expect(request).toHaveBeenCalledWith("/api/knowledge/search", {
      method: "POST",
      body: {
        kb_ids: ["kb-1"],
        query: "退款政策",
        top_k: 5,
        candidate_limit: 20,
      },
    });
  });

  it("forwards explicit topK and candidateLimit", async () => {
    await searchKnowledge({
      kbIds: ["kb-1", "kb-2"],
      query: "退款",
      topK: 3,
      candidateLimit: 50,
    });
    expect(request).toHaveBeenCalledTimes(1);
    const [, options] = request.mock.calls[0];
    expect(options.body).toEqual({
      kb_ids: ["kb-1", "kb-2"],
      query: "退款",
      top_k: 3,
      candidate_limit: 50,
    });
  });
});
