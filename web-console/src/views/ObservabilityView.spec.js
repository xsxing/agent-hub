import { beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";

const routerMock = vi.hoisted(() => ({
  route: { query: {}, params: {} },
  replace: vi.fn(),
  push: vi.fn(),
}));

vi.mock("vue-router", () => ({
  useRoute: () => routerMock.route,
  useRouter: () => ({ replace: routerMock.replace, push: routerMock.push }),
}));

vi.mock("../api/observability", () => ({
  getObservabilityOverview: vi.fn(),
  getUsageTimeseries: vi.fn(),
}));

import {
  getObservabilityOverview,
  getUsageTimeseries,
} from "../api/observability";
import { useAuthStore } from "../stores/auth";
import ObservabilityView from "./ObservabilityView.vue";

const OVERVIEW = {
  from: "2026-12-14T00:00:00Z",
  to: "2026-12-21T00:00:00Z",
  runs: {
    total: 12,
    completed: 10,
    error: 1,
    cancelled: 1,
    loop_cap: 0,
    quota_exceeded: 0,
  },
  error_rate: 1 / 12,
  latency_ms: { avg: 1500, p95: 2400 },
  tokens: { prompt: 1200, completion: 300, cached: 100 },
  cost_usd: 0.1234,
  tools: [
    {
      tool: "search",
      calls: 10,
      failures: 1,
      failure_rate: 0.1,
      avg_duration_ms: 120,
    },
  ],
  approvals: { approved: 2, rejected: 1, cancelled: 0 },
  llm_retries: 3,
  llm_fallbacks: 1,
};

const MODEL_ROWS = [
  {
    date: "2026-12-20",
    group: "deepseek-chat",
    prompt_tokens: 1000,
    completion_tokens: 250,
    cost_usd: 0.1,
    calls: 4,
  },
  {
    date: "2026-12-21",
    group: "deepseek-chat",
    prompt_tokens: 200,
    completion_tokens: 50,
    cost_usd: 0.0234,
    calls: 2,
  },
];

const AGENT_ROWS = [
  {
    date: "2026-12-20",
    group: "chat",
    prompt_tokens: 1200,
    completion_tokens: 300,
    cost_usd: 0.1234,
    calls: 6,
  },
];

function setupAdmin() {
  const pinia = createPinia();
  setActivePinia(pinia);
  const auth = useAuthStore();
  auth.user = { id: 1, username: "admin", role: "admin" };
  return pinia;
}

beforeEach(() => {
  vi.clearAllMocks();
  getObservabilityOverview.mockResolvedValue(OVERVIEW);
  getUsageTimeseries.mockImplementation(async ({ groupBy }) => ({
    group_by: groupBy,
    interval: "day",
    rows: groupBy === "agent" ? AGENT_ROWS : MODEL_ROWS,
  }));
});

describe("ObservabilityView", () => {
  it("loads overview and timeseries and renders metric cards and tables", async () => {
    const pinia = setupAdmin();
    const wrapper = mount(ObservabilityView, {
      global: { plugins: [pinia] },
    });
    await flushPromises();

    expect(getObservabilityOverview).toHaveBeenCalledTimes(1);
    expect(getObservabilityOverview.mock.calls[0][0].from).toBeTruthy();
    expect(getUsageTimeseries).toHaveBeenCalledWith(
      expect.objectContaining({ interval: "day", groupBy: "model" })
    );
    expect(getUsageTimeseries).toHaveBeenCalledWith(
      expect.objectContaining({ interval: "day", groupBy: "agent" })
    );

    const text = wrapper.text();
    expect(text).toContain("观测与成本");
    expect(text).toContain("总运行");
    expect(text).toContain("12");
    expect(text).toContain("错误率");
    expect(text).toContain("8.3%");
    expect(text).toContain("平均延迟");
    expect(text).toContain("1.50 s");
    expect(text).toContain("总费用");
    expect(text).toContain("$0.1234");
    expect(text).toContain("重试 / Fallback");
    expect(text).toContain("3 / 1");
    expect(text).toContain("工具失败率");
    expect(text).toContain("deepseek-chat");
    expect(text).toContain("chat");
    expect(text).toContain("search");
    expect(text).toContain("每日 Token");
    expect(text).toContain("每日费用（USD）");

    wrapper.unmount();
  });

  it("switches between 7 and 30 day ranges and refetches", async () => {
    const pinia = setupAdmin();
    const wrapper = mount(ObservabilityView, {
      global: { plugins: [pinia] },
    });
    await flushPromises();
    const firstFrom = getObservabilityOverview.mock.calls[0][0].from;

    const button = wrapper
      .findAll("button")
      .find((item) => item.text().includes("近 30 天"));
    expect(button).toBeTruthy();
    await button.trigger("click");
    await flushPromises();

    expect(getObservabilityOverview).toHaveBeenCalledTimes(2);
    const secondFrom = getObservabilityOverview.mock.calls[1][0].from;
    expect(new Date(secondFrom).getTime()).toBeLessThan(
      new Date(firstFrom).getTime()
    );
    expect(button.attributes("aria-pressed")).toBe("true");
    wrapper.unmount();
  });

  it("shows empty state when the range has no data", async () => {
    getObservabilityOverview.mockResolvedValue({
      ...OVERVIEW,
      runs: {
        total: 0,
        completed: 0,
        error: 0,
        cancelled: 0,
        loop_cap: 0,
        quota_exceeded: 0,
      },
      error_rate: 0,
      latency_ms: { avg: null, p95: null },
      tokens: { prompt: 0, completion: 0, cached: 0 },
      cost_usd: 0,
      tools: [],
      approvals: { approved: 0, rejected: 0, cancelled: 0 },
      llm_retries: 0,
      llm_fallbacks: 0,
    });
    getUsageTimeseries.mockResolvedValue({ rows: [] });
    const pinia = setupAdmin();
    const wrapper = mount(ObservabilityView, {
      global: { plugins: [pinia] },
    });
    await flushPromises();
    expect(wrapper.text()).toContain("暂无运行或用量数据");
    expect(wrapper.text()).toContain("暂无模型用量");
    expect(wrapper.text()).toContain("暂无工具调用记录");
    wrapper.unmount();
  });

  it("shows a readable error state and retries", async () => {
    getObservabilityOverview.mockRejectedValueOnce(new Error("boom"));
    const pinia = setupAdmin();
    const wrapper = mount(ObservabilityView, {
      global: { plugins: [pinia] },
    });
    await flushPromises();
    expect(wrapper.text()).toContain("加载观测数据失败");

    const retry = wrapper
      .findAll("button")
      .find((item) => item.text() === "重试");
    expect(retry).toBeTruthy();
    await retry.trigger("click");
    await flushPromises();
    expect(getObservabilityOverview).toHaveBeenCalledTimes(2);
    expect(wrapper.text()).toContain("总运行");
    wrapper.unmount();
  });

  it("redirects non-admin users away from the page", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const auth = useAuthStore();
    auth.user = { id: 2, username: "user", role: "user" };
    const wrapper = mount(ObservabilityView, {
      global: { plugins: [pinia] },
    });
    await flushPromises();
    expect(routerMock.replace).toHaveBeenCalledWith("/agents/chat");
    expect(getObservabilityOverview).not.toHaveBeenCalled();
    wrapper.unmount();
  });
});
