import { describe, expect, it } from "vitest";
import {
  buildRegressionCase,
  buildRegressionJsonl,
  evaluateRegressionDraft,
  evaluateRule,
  parseFeedbackExport,
  trimMessages,
} from "./feedbackRegression";

const ORDER_CASE = {
  id: "feedback-1",
  kind: "agent",
  agent: "chat",
  input: {
    messages: [
      { role: "user", content: "订单 ORD-042 已作废，改发 ORD-057。只输出有效订单号。" },
    ],
  },
  expected: null,
  metadata: {
    source: "feedback",
    rating: "down",
    comment: "答错了",
    bad_answer: "ORD-042",
  },
};

describe("evaluateRule", () => {
  it("matches equals exactly", () => {
    expect(evaluateRule("equals", "ORD-057", "ORD-057").passed).toBe(true);
    expect(evaluateRule("equals", "ORD-057", "ORD-057 ").passed).toBe(false);
  });

  it("matches contains semantics (all substrings)", () => {
    expect(evaluateRule("contains", ["ORD", "057"], "id=ORD-057").passed).toBe(true);
    expect(evaluateRule("contains", ["ORD", "999"], "id=ORD-057").passed).toBe(false);
  });

  it("matches regex via search and reports invalid regex", () => {
    expect(evaluateRule("regex", "^ORD-\\d+$", "ORD-042").passed).toBe(true);
    expect(evaluateRule("regex", "[", "ORD-042").passed).toBe(false);
    expect(evaluateRule("regex", "[", "ORD-042").detail).toContain("非法正则");
  });
});

describe("evaluateRegressionDraft", () => {
  it("flags a rule that is too wide because old answer also passes", () => {
    const result = evaluateRegressionDraft({
      rule: "regex",
      referenceAnswer: "ORD-057",
      ruleValue: "^ORD-\\d+$",
      badAnswer: "ORD-042",
    });
    expect(result.old.passed).toBe(true);
    expect(result.reference.passed).toBe(true);
    expect(result.canExport).toBe(false);
    expect(result.hint).toContain("规则太宽");
  });

  it("allows export when old answer fails and reference passes", () => {
    const result = evaluateRegressionDraft({
      rule: "equals",
      referenceAnswer: "ORD-057",
      badAnswer: "ORD-042",
    });
    expect(result.old.passed).toBe(false);
    expect(result.reference.passed).toBe(true);
    expect(result.canExport).toBe(true);
    expect(result.expected).toEqual({ equals: "ORD-057" });
  });

  it("blocks export when reference answer itself fails", () => {
    const result = evaluateRegressionDraft({
      rule: "equals",
      referenceAnswer: "ORD-099",
      ruleValue: "ORD-057",
      badAnswer: "ORD-042",
    });
    expect(result.canExport).toBe(false);
    expect(result.hint).toContain("检查规则");
  });

  it("converts contains rule to an array and handles blank reference", () => {
    const result = evaluateRegressionDraft({
      rule: "contains",
      referenceAnswer: "ORD-057",
      badAnswer: "ORD-042",
    });
    expect(result.expected).toEqual({ contains: ["ORD-057"] });
    expect(result.canExport).toBe(true);
    const blank = evaluateRegressionDraft({
      rule: "contains",
      referenceAnswer: "   ",
      badAnswer: "ORD-042",
    });
    expect(blank.canExport).toBe(false);
  });
});

describe("parseFeedbackExport and trimMessages", () => {
  it("parses NDJSON skipping blank and bad lines", () => {
    const raw = `${JSON.stringify(ORDER_CASE)}\n\nnot-json\n`;
    const items = parseFeedbackExport(raw);
    expect(items).toHaveLength(1);
    expect(items[0].id).toBe("feedback-1");
  });

  it("accepts a single JSON object returned by request()", () => {
    const items = parseFeedbackExport(ORDER_CASE);
    expect(items).toHaveLength(1);
    expect(items[0].id).toBe("feedback-1");
  });

  it("trims selected messages keeping order", () => {
    const messages = [
      { role: "user", content: "a" },
      { role: "assistant", content: "b" },
      { role: "user", content: "c" },
    ];
    expect(trimMessages(messages, [2, 0])).toEqual([
      { role: "user", content: "a" },
      { role: "user", content: "c" },
    ]);
  });
});

describe("buildRegressionCase", () => {
  it("keeps bad/reference answers out of model input and includes expected", () => {
    const item = buildRegressionCase(ORDER_CASE, {
      messages: ORDER_CASE.input.messages,
      rule: "equals",
      referenceAnswer: "ORD-057",
    });
    expect(item.expected).toEqual({ equals: "ORD-057" });
    expect(item.input.messages).toEqual(ORDER_CASE.input.messages);
    // 模型输入只有原题/上文，不附加旧回答或参考答案消息
    expect(item.input.messages).toHaveLength(1);
    expect(item.input.messages[0].role).toBe("user");
    expect(item.metadata.bad_answer).toBe("ORD-042");
    expect(item.metadata.reference_answer).toBe("ORD-057");
  });

  it("returns null when export gate is not satisfied", () => {
    expect(
      buildRegressionCase(ORDER_CASE, {
        messages: ORDER_CASE.input.messages,
        rule: "regex",
        referenceAnswer: "ORD-057",
        ruleValue: "^ORD-\\d+$",
      })
    ).toBeNull();
  });

  it("serializes jsonl with trailing newline", () => {
    const built = buildRegressionCase(ORDER_CASE, {
      messages: ORDER_CASE.input.messages,
      rule: "equals",
      referenceAnswer: "ORD-057",
    });
    const text = buildRegressionJsonl([built]);
    expect(text.endsWith("\n")).toBe(true);
    expect(JSON.parse(text.trim()).expected).toEqual({ equals: "ORD-057" });
  });
});
