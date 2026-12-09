import { describe, expect, it } from "vitest";
import {
  exhaustiveLabel,
  formatScore,
  retrievalModeLabel,
  scoreLabel,
} from "./knowledgeDisplay";

describe("formatScore", () => {
  it("formats finite scores with three decimals", () => {
    expect(formatScore(0)).toBe("0.000");
    expect(formatScore(0.12345)).toBe("0.123");
    expect(formatScore(1)).toBe("1.000");
    expect(formatScore("0.5")).toBe("0.500");
  });

  it("shows a dash for missing or invalid scores", () => {
    expect(formatScore(undefined)).toBe("—");
    expect(formatScore("abc")).toBe("—");
    // 保持原有 Number() 转换行为：null 会被当作 0。
    expect(formatScore(null)).toBe("0.000");
  });
});

describe("retrievalModeLabel", () => {
  it("maps every retrieval mode to a readable label", () => {
    expect(retrievalModeLabel("hybrid_rerank")).toBe("混合检索 + 重排");
    expect(retrievalModeLabel("hybrid")).toBe("混合检索");
    expect(retrievalModeLabel("vector_rerank")).toBe("向量检索 + 重排");
    expect(retrievalModeLabel("vector")).toBe("向量检索");
  });

  it("falls back for unknown or missing modes", () => {
    expect(retrievalModeLabel("other")).toBe("检索");
    expect(retrievalModeLabel(undefined)).toBe("检索");
  });
});

describe("scoreLabel", () => {
  it("labels rerank and cosine scores as relevance", () => {
    expect(scoreLabel("rerank")).toBe("相关度");
    expect(scoreLabel("cosine")).toBe("相关度");
  });

  it("labels rrf as a ranking score", () => {
    expect(scoreLabel("rrf")).toBe("排序分");
  });

  it("falls back for unknown or missing score kinds", () => {
    expect(scoreLabel("other")).toBe("分数");
    expect(scoreLabel(undefined)).toBe("分数");
  });
});

describe("exhaustiveLabel", () => {
  it("shows full rerank hint only when exhaustive", () => {
    expect(exhaustiveLabel(true)).toBe("全量重排");
    expect(exhaustiveLabel(false)).toBe("");
    expect(exhaustiveLabel(undefined)).toBe("");
  });
});
