import { describe, expect, it } from "vitest";
import { mount } from "@vue/test-utils";
import ApprovalCard from "./ApprovalCard.vue";

function mountCard(approval, options = {}) {
  return mount(ApprovalCard, {
    props: { approval, ...options },
  });
}

function baseApproval(overrides = {}) {
  return {
    id: "a-1",
    tool: "terminal",
    arguments_summary: '{"command": "ls"}',
    expires_at: "",
    ...overrides,
  };
}

describe("ApprovalCard 不可信内容警告", () => {
  it("仅在 influenced_by_untrusted 为 true 时显示警告", () => {
    const warned = mountCard(
      baseApproval({ influenced_by_untrusted: true })
    );
    expect(warned.find(".untrusted-warning").exists()).toBe(true);
    expect(warned.get(".untrusted-warning").text()).toContain(
      "可能受外部内容影响"
    );
    expect(warned.get(".untrusted-warning").attributes("role")).toBe("alert");

    for (const flag of [false, undefined, null, "true"]) {
      const wrapper = mountCard(
        baseApproval({ influenced_by_untrusted: flag })
      );
      expect(wrapper.find(".untrusted-warning").exists()).toBe(false);
    }
  });
});

describe("ApprovalCard 完整操作详情", () => {
  it("展示完整命令、路径、操作类型与内容预览", () => {
    const longCommand =
      "python scripts/migrate.py --env production --dry-run " +
      "x".repeat(400);
    const wrapper = mountCard(
      baseApproval({
        detail: {
          command: longCommand,
          path: "workspace/reports/q4.md",
          action: "str_replace",
          content: "旧内容\n新内容",
        },
      })
    );

    const values = wrapper.findAll(".detail-value").map((node) => node.text());
    expect(values).toContain(longCommand);
    expect(values).toContain("workspace/reports/q4.md");
    expect(values).toContain("str_replace");
    expect(values).toContain("旧内容\n新内容");
    // 完整命令没有被摘要截断
    expect(values[0]).toHaveLength(longCommand.length);
    expect(wrapper.findAll(".detail-label").map((node) => node.text())).toEqual([
      "完整命令",
      "目标路径",
      "操作类型",
      "内容预览",
    ]);
  });

  it("完整参数以脱敏后的文本展示", () => {
    const wrapper = mountCard(
      baseApproval({
        detail: {
          command: "curl https://example.test",
          arguments: {
            api_key: "***",
            target: "/workspace/a.txt",
            nested: { token: "[REDACTED]" },
          },
        },
      })
    );

    const argumentText = wrapper.findAll(".detail-value").at(-1).text();
    expect(argumentText).toContain('"api_key": "***"');
    expect(argumentText).toContain('"target": "/workspace/a.txt"');
    expect(argumentText).toContain('"token": "[REDACTED]"');
    expect(argumentText).not.toContain("sk-live-secret");
  });

  it("长内容可展开/收起且完整保留", async () => {
    const longContent = "A".repeat(2000);
    const wrapper = mountCard(
      baseApproval({ detail: { content: longContent } })
    );

    const body = wrapper.get(".detail-body");
    expect(body.exists()).toBe(true);
    expect(body.attributes("tabindex")).toBe("0");
    expect(body.attributes("style") || "").not.toContain("display: none");
    expect(body.text()).toContain(longContent);

    const toggle = wrapper.get(".detail-toggle");
    expect(toggle.attributes("aria-expanded")).toBe("true");
    expect(toggle.text()).toBe("收起完整操作内容");

    await toggle.trigger("click");
    expect(wrapper.get(".detail-body").attributes("style")).toContain(
      "display: none"
    );
    expect(wrapper.get(".detail-toggle").attributes("aria-expanded")).toBe(
      "false"
    );
    expect(wrapper.get(".detail-toggle").text()).toBe("查看完整操作内容");

    await wrapper.get(".detail-toggle").trigger("click");
    expect(wrapper.get(".detail-body").attributes("style") || "").not.toContain(
      "display: none"
    );
  });

  it("详情内容使用文本插值，不渲染原始 HTML", () => {
    const payload = '<img src=x onerror="alert(1)">';
    const wrapper = mountCard(
      baseApproval({ detail: { content: payload } })
    );

    expect(wrapper.find("img").exists()).toBe(false);
    expect(wrapper.findAll(".detail-value").at(-1).text()).toBe(payload);
  });
});

describe("ApprovalCard 向后兼容", () => {
  it("旧审批载荷缺少 detail/influenced 字段时回退到摘要且不报错", () => {
    const wrapper = mountCard(
      baseApproval({ arguments_summary: '{"path": "/workspace/a"}' })
    );

    expect(wrapper.find(".untrusted-warning").exists()).toBe(false);
    expect(wrapper.find(".detail").exists()).toBe(false);
    expect(wrapper.get(".summary-body").text()).toBe(
      '{"path": "/workspace/a"}'
    );
  });

  it("detail 为空对象时同样回退到摘要", () => {
    const wrapper = mountCard(baseApproval({ detail: {} }));

    expect(wrapper.find(".untrusted-warning").exists()).toBe(false);
    expect(wrapper.find(".detail").exists()).toBe(false);
    expect(wrapper.find(".summary-body").exists()).toBe(true);
  });

  it("缺少摘要时显示空状态而不是抛错", () => {
    const wrapper = mountCard({ id: "a-1", tool: "terminal" });

    expect(wrapper.get(".summary-empty").text()).toContain("没有可展示");
    expect(wrapper.find(".detail").exists()).toBe(false);
  });

  it("警告出现时仍可正常提交决策", async () => {
    const wrapper = mountCard(
      baseApproval({ influenced_by_untrusted: true })
    );

    await wrapper.get(".btn-primary").trigger("click");
    expect(wrapper.emitted("decide")).toEqual([
      [{ decision: "approve", reason: "" }],
    ]);
  });
});

describe("ApprovalCard 风险等级", () => {
  it("展示风险等级与命中原因", () => {
    const wrapper = mountCard(
      baseApproval({
        risk_level: "high",
        risk_reason: "受影响运行中的命令包含网络外传工具",
      })
    );

    expect(wrapper.get(".risk-badge").text()).toBe("高风险");
    expect(wrapper.get(".risk-reason").text()).toContain(
      "网络外传工具"
    );
  });

  it("中/低风险显示对应文案", () => {
    expect(
      mountCard(baseApproval({ risk_level: "medium" })).get(".risk-badge").text()
    ).toBe("中风险");
    expect(
      mountCard(baseApproval({ risk_level: "low" })).get(".risk-badge").text()
    ).toBe("低风险");
  });

  it("旧审批缺少风险字段时不显示徽标与原因", () => {
    const wrapper = mountCard(baseApproval());
    expect(wrapper.find(".risk-badge").exists()).toBe(false);
    expect(wrapper.find(".risk-reason").exists()).toBe(false);
  });
});
