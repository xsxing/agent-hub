// 点踩反馈 → 回归用例：与 evals/checks.py 保持一致的确定性规则语义。
// 规则：完全相等（equals）、包含（contains）、正则匹配（regex）。
// 所有判定都在本地执行，不请求模型。

export const RULE_OPTIONS = [
  { value: "equals", label: "完全相等" },
  { value: "contains", label: "包含" },
  { value: "regex", label: "正则匹配" },
];

export const RULE_LABELS = Object.fromEntries(
  RULE_OPTIONS.map((option) => [option.value, option.label])
);

function text(value) {
  return typeof value === "string" ? value : "";
}

function trimForDisplay(value, limit = 80) {
  const normalized = text(value).replace(/\s+/g, " ").trim();
  if (normalized.length <= limit) return normalized;
  return `${normalized.slice(0, limit)}…`;
}

function normalizeContainsList(expected) {
  if (Array.isArray(expected)) {
    return expected.filter((item) => typeof item === "string" && item.length > 0);
  }
  if (typeof expected === "string" && expected) return [expected];
  return [];
}

/** 按规则判定输出；返回 {passed, detail}，与 evals/checks.py 语义对齐。 */
export function evaluateRule(rule, expected, output) {
  const value = text(output);
  if (rule === "equals") {
    const target = typeof expected === "string" ? expected : "";
    if (value === target) return { passed: true, detail: "与期望完全相等" };
    return { passed: false, detail: `期望 ${JSON.stringify(target)}，实际 ${JSON.stringify(value)}` };
  }
  if (rule === "contains") {
    const needles = normalizeContainsList(expected);
    if (!needles.length) return { passed: false, detail: "请填写要包含的内容" };
    const missing = needles.filter((needle) => !value.includes(needle));
    if (!missing.length) return { passed: true, detail: "全部包含" };
    return { passed: false, detail: `缺少: ${JSON.stringify(missing)}` };
  }
  if (rule === "regex") {
    const pattern = typeof expected === "string" ? expected : "";
    if (!pattern) return { passed: false, detail: "请填写正则表达式" };
    let re;
    try {
      re = new RegExp(pattern);
    } catch (error) {
      return { passed: false, detail: `非法正则: ${error && error.message ? error.message : pattern}` };
    }
    const match = re.exec(value);
    if (match) return { passed: true, detail: `匹配: ${JSON.stringify(match[0])}` };
    return { passed: false, detail: `未匹配: ${pattern}` };
  }
  return { passed: false, detail: "未知规则" };
}

/**
 * 计算编辑中的回归用例判定结果。
 * ruleValue 为规则内容（期望文本/包含文本/正则表达式）；留空时
 * equals/contains 使用参考答案作为规则内容，regex 则必须显式填写。
 * @param {{rule: string, referenceAnswer: string, ruleValue?: string, badAnswer: string}} input
 */
export function evaluateRegressionDraft({ rule, referenceAnswer, ruleValue, badAnswer }) {
  const answer = text(referenceAnswer).trim();
  const bad = text(badAnswer);
  const explicit = text(ruleValue).trim();
  const target = explicit || (rule === "regex" ? "" : answer);

  let ruleError = "";
  if (!answer) ruleError = "请填写参考答案";
  else if (!target) ruleError = rule === "regex" ? "请填写正则表达式" : "请填写规则内容";
  else if (rule === "regex") {
    try {
      new RegExp(target);
    } catch (error) {
      ruleError = `非法正则: ${error && error.message ? error.message : target}`;
    }
  } else if (rule !== "equals" && rule !== "contains") {
    ruleError = "未知规则";
  }

  const expectedValue = rule === "contains" ? [target] : target;
  const oldResult = ruleError
    ? { passed: false, detail: ruleError }
    : evaluateRule(rule, expectedValue, bad);
  const referenceResult = ruleError
    ? { passed: false, detail: ruleError }
    : evaluateRule(rule, expectedValue, answer);

  let hint = "";
  if (ruleError) {
    hint = ruleError;
  } else if (oldResult.passed && referenceResult.passed) {
    hint = "规则太宽，没抓住原来的错";
  } else if (!referenceResult.passed) {
    hint = "参考答案未通过，请检查规则";
  } else if (!oldResult.passed && referenceResult.passed) {
    hint = "可以加入回归集";
  }

  return {
    old: oldResult,
    reference: referenceResult,
    hint,
    canExport: !ruleError && !oldResult.passed && referenceResult.passed,
    expected: ruleError ? null : { [rule]: expectedValue },
    expectedValue,
  };
}

/** 解析管理员导出接口返回的 NDJSON 文本为候选反馈列表。 */
export function parseFeedbackExport(raw) {
  // request() 在只有一行且是合法 JSON 时会直接返回对象；这里统一兼容。
  if (raw && typeof raw === "object" && !Array.isArray(raw)) {
    return raw.metadata ? [raw] : [];
  }
  if (Array.isArray(raw)) {
    return raw.filter((item) => item && typeof item === "object" && item.metadata);
  }
  const source = typeof raw === "string" ? raw : "";
  const items = [];
  for (const line of source.split(/\r?\n/)) {
    const trimmed = line.trim();
    if (!trimmed) continue;
    try {
      const item = JSON.parse(trimmed);
      if (item && typeof item === "object" && item.metadata) items.push(item);
    } catch {
      // 忽略坏行，避免单行破坏整份列表
    }
  }
  return items;
}

/** 把候选反馈的上下文裁剪为管理员选中的消息索引（保证顺序不变）。 */
export function trimMessages(messages, selectedIndexes) {
  const list = Array.isArray(messages) ? messages : [];
  const selected =
    selectedIndexes instanceof Set ? selectedIndexes : new Set(selectedIndexes || []);
  return list
    .filter((_, index) => selected.has(index))
    .map((message) => ({
      role: message.role,
      content: text(message.content),
    }));
}

/**
 * 生成一条带 expected 的回归用例；不满足导出条件时返回 null。
 * 旧回答与参考答案只留在 metadata（评分侧），不进入 input.messages。
 */
export function buildRegressionCase(
  item,
  { messages, rule, referenceAnswer, ruleValue = "" }
) {
  if (!item || typeof item !== "object") return null;
  const metadata = item.metadata && typeof item.metadata === "object" ? item.metadata : {};
  const draft = evaluateRegressionDraft({
    rule,
    referenceAnswer,
    ruleValue,
    badAnswer: metadata.bad_answer,
  });
  if (!draft.canExport) return null;
  const sourceMessages = Array.isArray(messages) ? messages : [];
  const context = sourceMessages.map((message) => ({
    role: message && message.role,
    content: text(message && message.content),
  }));
  return {
    id: item.id,
    kind: item.kind || "agent",
    agent: item.agent || "chat",
    input: { messages: context },
    expected: draft.expected,
    metadata: {
      ...metadata,
      reference_answer: text(referenceAnswer).trim(),
      regression_rule: rule,
    },
  };
}

/** 把多条回归用例序列化为 JSONL 文本。 */
export function buildRegressionJsonl(cases) {
  const list = Array.isArray(cases) ? cases.filter(Boolean) : [];
  return list.map((item) => JSON.stringify(item)).join("\n") + (list.length ? "\n" : "");
}

/** 列表摘要辅助 */
export function feedbackSummary(item) {
  const metadata = item && item.metadata && typeof item.metadata === "object" ? item.metadata : {};
  return {
    id: item && item.id ? item.id : "",
    comment: text(metadata.comment),
    badAnswerPreview: trimForDisplay(metadata.bad_answer),
    createdAt: text(metadata.created_at),
  };
}
