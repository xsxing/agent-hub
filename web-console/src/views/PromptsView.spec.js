import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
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

vi.mock("../api/prompts", () => ({
  getPromptOverview: vi.fn(),
  listPromptVersions: vi.fn(),
  createPromptVersion: vi.fn(),
  updatePromptVersion: vi.fn(),
  deletePromptVersion: vi.fn(),
  publishPromptVersion: vi.fn(),
  rollbackPromptVersion: vi.fn(),
  listPromptExperiments: vi.fn(),
  createPromptExperiment: vi.fn(),
  updatePromptExperiment: vi.fn(),
  deletePromptExperiment: vi.fn(),
  startPromptExperiment: vi.fn(),
  stopPromptExperiment: vi.fn(),
}));

import {
  createPromptVersion,
  getPromptOverview,
  listPromptExperiments,
  listPromptVersions,
  publishPromptVersion,
} from "../api/prompts";
import PromptsView from "./PromptsView.vue";

const mounted = [];

const overviewAgents = [
  {
    agent_name: "chat",
    title: "日常聊天",
    description: "chat agent",
    preset_system_prompt: "预设提示词",
    versions_count: 2,
    published_version: { id: 2, version: 2, status: "published", label: "v2" },
    active_experiment: null,
  },
];

const versions = [
  {
    id: 1,
    agent_name: "chat",
    version: 1,
    system_prompt: "旧提示词",
    status: "archived",
    label: "v1",
    notes: "",
    created_at: "2026-01-01T00:00:00+00:00",
    published_at: "2026-01-01T00:00:00+00:00",
    archived_at: "2026-01-02T00:00:00+00:00",
  },
  {
    id: 2,
    agent_name: "chat",
    version: 2,
    system_prompt: "当前提示词",
    status: "published",
    label: "v2",
    notes: "说明",
    created_at: "2026-01-02T00:00:00+00:00",
    published_at: "2026-01-02T00:00:00+00:00",
    archived_at: null,
  },
];

const experiments = [
  {
    id: 7,
    agent_name: "chat",
    name: "AB 实验",
    variant_a_version_id: 1,
    variant_b_version_id: 2,
    traffic_b_percent: 30,
    status: "active",
  },
];

async function mountView() {
  const pinia = createPinia();
  setActivePinia(pinia);
  const wrapper = mount(PromptsView, { global: { plugins: [pinia] } });
  mounted.push(wrapper);
  await flushPromises();
  await flushPromises();
  return wrapper;
}

beforeEach(() => {
  vi.clearAllMocks();
  getPromptOverview.mockResolvedValue({ agents: overviewAgents });
  listPromptVersions.mockResolvedValue(versions);
  listPromptExperiments.mockResolvedValue(experiments);
  createPromptVersion.mockResolvedValue({ id: 3, version: 3, status: "draft" });
  publishPromptVersion.mockResolvedValue({ ...versions[1], status: "published" });
});

afterEach(() => {
  while (mounted.length) mounted.pop().unmount();
});

describe("PromptsView", () => {
  it("renders agents, versions and experiments from admin API", async () => {
    const wrapper = await mountView();
    expect(getPromptOverview).toHaveBeenCalledTimes(1);
    expect(listPromptVersions).toHaveBeenCalledWith("chat");
    expect(listPromptExperiments).toHaveBeenCalledWith("chat");
    const text = wrapper.text();
    expect(text).toContain("提示词版本与实验");
    expect(text).toContain("日常聊天");
    expect(text).toContain("AB 实验");
    expect(text).toContain("已归档");
    expect(text).toContain("进行中");
  });

  it("creates a draft from the prefilled preset prompt", async () => {
    const wrapper = await mountView();
    const createButton = wrapper
      .findAll("button")
      .find((button) => button.text() === "从当前文本创建草稿");
    expect(createButton).toBeTruthy();
    await createButton.trigger("click");
    await flushPromises();
    expect(createPromptVersion).toHaveBeenCalledWith(
      "chat",
      expect.objectContaining({ system_prompt: "预设提示词" })
    );
  });

  it("publishes a draft version", async () => {
    listPromptVersions.mockResolvedValue([
      { ...versions[0], id: 3, version: 3, status: "draft", label: "draft" },
      versions[1],
    ]);
    const wrapper = await mountView();
    const publishButton = wrapper
      .findAll("button")
      .find((button) => button.text() === "发布");
    expect(publishButton).toBeTruthy();
    await publishButton.trigger("click");
    await flushPromises();
    expect(publishPromptVersion).toHaveBeenCalledWith("chat", 3);
  });
});
