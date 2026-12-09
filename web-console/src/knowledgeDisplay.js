// 知识库检索结果的展示文案与分数格式化（便于单测复用）。

/** 把 0-1 的最终排序分格式化为三位小数；非法值显示为破折号。 */
export function formatScore(score) {
  const value = Number(score);
  return Number.isFinite(value) ? value.toFixed(3) : "—";
}

const RETRIEVAL_MODE_LABELS = {
  hybrid_rerank: "混合检索 + 重排",
  hybrid: "混合检索",
  vector_rerank: "向量检索 + 重排",
  vector: "向量检索",
};

/** 检索模式的可读文案；未知或缺失时回退为通用“检索”。 */
export function retrievalModeLabel(mode) {
  return RETRIEVAL_MODE_LABELS[mode] || "检索";
}

/**
 * 结果分数的可读标签：
 * - rerank / cosine 都是可解释的“相关度”；
 * - rrf 只是融合名次分，标为“排序分”，避免被误读为概率。
 */
export function scoreLabel(scoreKind) {
  if (scoreKind === "rerank" || scoreKind === "cosine") return "相关度";
  if (scoreKind === "rrf") return "排序分";
  return "分数";
}

/** 穷举重排提示；未穷举时返回空串，便于模板条件渲染。 */
export function exhaustiveLabel(exhaustive) {
  return exhaustive ? "全量重排" : "";
}
