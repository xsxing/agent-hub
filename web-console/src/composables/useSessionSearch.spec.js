import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  SEARCH_DEBOUNCE_MS,
  normalizeSearchResponse,
  normalizeSearchResult,
  useSessionSearch,
} from "./useSessionSearch";

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

beforeEach(() => {
  vi.useFakeTimers();
});

afterEach(() => {
  vi.useRealTimers();
});

describe("search response normalization", () => {
  it("normalizes items and keeps total", () => {
    const data = normalizeSearchResponse({
      items: [
        {
          session_id: "s1",
          agent: "chat",
          workspace_id: "w1",
          title: "标题",
          snippet: "…关键词…",
          match_count: 2,
          updated_at: "2026-12-20T00:00:00Z",
        },
      ],
      total: 5,
    });
    expect(data.total).toBe(5);
    expect(data.items[0]).toEqual({
      sessionId: "s1",
      agent: "chat",
      workspaceId: "w1",
      title: "标题",
      snippet: "…关键词…",
      matchCount: 2,
      updatedAt: "2026-12-20T00:00:00Z",
    });
  });

  it("returns null for invalid result and defaults missing fields", () => {
    expect(normalizeSearchResult(null)).toBeNull();
    expect(normalizeSearchResult({ title: "x" })).toBeNull();
    expect(normalizeSearchResult({ session_id: "s2" })).toMatchObject({
      sessionId: "s2",
      title: "新会话",
      snippet: "",
      matchCount: 0,
    });
  });
});

describe("useSessionSearch", () => {
  it("debounces queries and passes workspace and agent filters", async () => {
    const search = vi.fn().mockResolvedValue({
      items: [
        { session_id: "s1", agent: "chat", title: "Alpha", snippet: "alpha" },
      ],
      total: 1,
    });
    const state = useSessionSearch({
      search,
      getWorkspaceId: () => "w1",
      getAgent: () => "chat",
    });

    state.query.value = "al";
    expect(search).not.toHaveBeenCalled();
    expect(state.loading.value).toBe(true);
    await vi.advanceTimersByTimeAsync(100);
    state.query.value = "alpha";
    await vi.advanceTimersByTimeAsync(SEARCH_DEBOUNCE_MS - 1);
    expect(search).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1);
    expect(search).toHaveBeenCalledTimes(1);
    expect(search).toHaveBeenCalledWith({
      q: "alpha",
      workspace_id: "w1",
      agent: "chat",
    });
    expect(state.results.value).toHaveLength(1);
    expect(state.total.value).toBe(1);
    expect(state.loading.value).toBe(false);
    expect(state.active.value).toBe(true);
    state.dispose();
  });

  it("clearing query restores idle state and discards pending requests", async () => {
    const pending = deferred();
    const search = vi.fn().mockReturnValue(pending.promise);
    const state = useSessionSearch({ search, debounceMs: 50 });

    state.query.value = "alpha";
    await vi.advanceTimersByTimeAsync(50);
    expect(search).toHaveBeenCalledTimes(1);
    expect(state.loading.value).toBe(true);

    state.clear();
    expect(state.query.value).toBe("");
    expect(state.active.value).toBe(false);
    expect(state.results.value).toEqual([]);
    expect(state.loading.value).toBe(false);

    pending.resolve({ items: [{ session_id: "late" }], total: 1 });
    await Promise.resolve();
    expect(state.results.value).toEqual([]);
    state.dispose();
  });

  it("ignores stale responses when query changes", async () => {
    const first = deferred();
    const second = deferred();
    const search = vi
      .fn()
      .mockReturnValueOnce(first.promise)
      .mockReturnValueOnce(second.promise);
    const state = useSessionSearch({ search, debounceMs: 20 });

    state.query.value = "one";
    await vi.advanceTimersByTimeAsync(20);
    state.query.value = "two";
    await vi.advanceTimersByTimeAsync(20);
    expect(search).toHaveBeenCalledTimes(2);

    second.resolve({ items: [{ session_id: "s2" }], total: 1 });
    await Promise.resolve();
    expect(state.results.value.map((item) => item.sessionId)).toEqual(["s2"]);

    first.resolve({ items: [{ session_id: "s1" }], total: 1 });
    await Promise.resolve();
    expect(state.results.value.map((item) => item.sessionId)).toEqual(["s2"]);
    state.dispose();
  });

  it("exposes errors and supports immediate retry", async () => {
    const search = vi
      .fn()
      .mockRejectedValueOnce(new Error("搜索服务不可用"))
      .mockResolvedValueOnce({ items: [{ session_id: "s1" }], total: 1 });
    const state = useSessionSearch({ search, debounceMs: 100 });

    state.query.value = "alpha";
    await vi.advanceTimersByTimeAsync(100);
    expect(state.error.value).toBe("搜索服务不可用");
    expect(state.results.value).toEqual([]);

    state.retry();
    await Promise.resolve();
    expect(search).toHaveBeenCalledTimes(2);
    expect(state.error.value).toBe("");
    expect(state.results.value.map((item) => item.sessionId)).toEqual(["s1"]);
    state.dispose();
  });
});
