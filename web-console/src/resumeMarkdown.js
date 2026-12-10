/**
 * 把简历 Markdown 按顶层标题切成可插入图片的区块。
 *
 * 返回 [{ start, text }]，start 是区块在原始 Markdown 中的字符偏移；
 * 代码围栏内的 # 不参与切分；区块保持原始文本（含换行）。
 */
export function splitMarkdownSections(markdown) {
  const source = typeof markdown === "string" ? markdown : "";
  if (!source) return [];

  const lines = source.match(/[^\n]*\n|[^\n]+$/g) || [];
  const sections = [];
  let offset = 0;
  let currentStart = 0;
  let fence = "";

  const push = (end) => {
    if (end > currentStart) {
      sections.push({ start: currentStart, text: source.slice(currentStart, end) });
    }
    currentStart = end;
  };

  for (const line of lines) {
    const lineStart = offset;
    offset += line.length;
    const trimmed = line.trimStart();

    if (fence) {
      if (trimmed.startsWith(fence)) fence = "";
      continue;
    }
    if (trimmed.startsWith("```") || trimmed.startsWith("~~~")) {
      fence = trimmed.slice(0, 3);
      continue;
    }
    const isSectionStart = /^#{1,6}\s/.test(trimmed) || /^【.+】/.test(trimmed);
    if (currentStart !== lineStart && isSectionStart) {
      push(lineStart);
    }
  }
  push(offset);
  return sections;
}

/** 在指定偏移插入 Markdown 片段，并补齐前后空行，避免与标题/正文粘连。 */
export function insertAtOffset(markdown, offset, snippet) {
  const source = typeof markdown === "string" ? markdown : "";
  const at = Number.isFinite(offset) ? Math.max(0, Math.min(offset, source.length)) : source.length;
  const before = source.slice(0, at);
  const after = source.slice(at);
  const lead = !before ? "" : before.endsWith("\n\n") ? "" : before.endsWith("\n") ? "\n" : "\n\n";
  const tail = after ? (after.startsWith("\n") ? "\n" : "\n\n") : "\n";
  return `${before}${lead}${snippet}${tail}${after}`;
}
