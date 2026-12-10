import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";
import UsagePanel from "./UsagePanel.vue";

const BASE_USAGE = {
  promptTokens: 1200,
  completionTokens: 300,
  totalTokens: 1500,
  // 服务端仍可能返回成本字段；面板必须忽略，不渲染任何金额。
  cost: 0.0123,
  costBasis: "cache_aware",
  latencyMs: 1500,
  llmCalls: 3,
  runs: 2,
  cacheHitTokens: 400,
  cacheMissTokens: 600,
  cacheWriteTokens: 50,
  cacheHitRate: 0.4,
  hasCacheReport: true,
  resetReasons: [{ key: "compression", count: 1 }],
};

function buttonByText(wrapper, text) {
  return wrapper.findAll("button").find((button) => button.text() === text);
}

function expand(wrapper) {
  return buttonByText(wrapper, "详情").trigger("click");
}

describe("UsagePanel", () => {
  it("renders the compact token and cache hit rate summary", () => {
    const wrapper = mount(UsagePanel, { props: { usage: BASE_USAGE } });

    expect(wrapper.text()).toContain("输入");
    expect(wrapper.text()).toContain("输出");
    expect(wrapper.text()).toContain("1,200");
    expect(wrapper.text()).toContain("40%");
  });

  it("does not render a refresh button", () => {
    const wrapper = mount(UsagePanel, { props: { usage: BASE_USAGE } });

    expect(buttonByText(wrapper, "刷新")).toBeUndefined();
  });

  it("never renders money or cost text even when usage carries cost fields", async () => {
    const wrapper = mount(UsagePanel, { props: { usage: BASE_USAGE } });

    expect(wrapper.text()).not.toMatch(/金额|成本|\$/);

    await expand(wrapper);

    expect(wrapper.text()).not.toMatch(/金额|成本|\$/);
  });

  it("exposes the cache hit rate as an accessible meter", () => {
    const wrapper = mount(UsagePanel, { props: { usage: BASE_USAGE } });
    const bar = wrapper.get('[role="progressbar"]');

    expect(bar.attributes("aria-valuenow")).toBe("40");
    expect(bar.attributes("aria-valuemin")).toBe("0");
    expect(bar.attributes("aria-valuemax")).toBe("100");
    expect(bar.attributes("aria-label")).toBe("缓存命中率");
  });

  it("shows cache details and reset reasons when expanded", async () => {
    const wrapper = mount(UsagePanel, { props: { usage: BASE_USAGE } });

    await expand(wrapper);

    expect(wrapper.text()).toContain("命中 400");
    expect(wrapper.text()).toContain("未命中 600");
    expect(wrapper.text()).toContain("写入 50");
    expect(wrapper.text()).toContain("1.50 s");
    expect(wrapper.text()).toContain("上下文压缩 ×1");
    expect(wrapper.text()).not.toMatch(/金额|成本|\$/);
  });

  it("shows 未上报 instead of 0% when the provider reports no cache data", async () => {
    const wrapper = mount(UsagePanel, {
      props: {
        usage: {
          ...BASE_USAGE,
          cacheHitTokens: null,
          cacheMissTokens: null,
          cacheWriteTokens: null,
          cacheHitRate: null,
          hasCacheReport: false,
        },
      },
    });

    expect(wrapper.text()).toContain("未上报");
    expect(wrapper.text()).not.toContain("0%");
    expect(wrapper.find('[role="progressbar"]').exists()).toBe(false);

    await expand(wrapper);
    expect(wrapper.text()).toContain("供应商未上报缓存用量");
  });

  it("shows an empty state when the session has no runs", () => {
    const wrapper = mount(UsagePanel, {
      props: { usage: { ...BASE_USAGE, runs: 0 } },
    });

    expect(wrapper.text()).toContain("暂无用量");
    expect(buttonByText(wrapper, "详情")).toBeUndefined();
  });

  it("shows a loading state", () => {
    const wrapper = mount(UsagePanel, { props: { loading: true } });

    expect(wrapper.text()).toContain("加载中");
  });

  it("shows a readable error without a refresh button", () => {
    const wrapper = mount(UsagePanel, {
      props: { usage: null, error: "用量加载失败" },
    });

    expect(wrapper.text()).toContain("用量加载失败");
    expect(buttonByText(wrapper, "刷新")).toBeUndefined();
  });
});
