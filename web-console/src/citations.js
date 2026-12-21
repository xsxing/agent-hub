// 知识库引用展示与跳转辅助：
// - normalizeCitations：把后端最小引用元数据归一化为稳定字段；
// - splitCitationText / enhanceCitationMarkers：把正文中的 `[n]` 标记变成
//   指向来源列表锚点的可点击链接（跳过代码块、已有链接等）；
// - jumpToCitation：滚动、聚焦并短暂高亮对应来源片段（tabindex=-1 可聚焦）。

/** 归一化引用列表；index 缺失时按顺序补齐，非法项丢弃。 */
export function normalizeCitations(raw) {
  if (!Array.isArray(raw)) return [];
  const result = [];
  for (const item of raw) {
    if (!item || typeof item !== "object") continue;
    const filename = typeof item.filename === "string" ? item.filename.trim() : "";
    const headingPath =
      typeof item.heading_path === "string"
        ? item.heading_path.trim()
        : typeof item.headingPath === "string"
          ? item.headingPath.trim()
          : "";
    const content = typeof item.content === "string" ? item.content : "";
    if (!filename && !content) continue;
    const rawIndex = Number(item.index);
    const index =
      Number.isInteger(rawIndex) && rawIndex > 0 ? rawIndex : result.length + 1;
    const seq = Number.isInteger(item.seq) ? item.seq : null;
    const rawScore =
      item.score === null || item.score === undefined || item.score === ""
        ? null
        : Number(item.score);
    result.push({
      index,
      filename,
      heading_path: headingPath,
      seq,
      content,
      score:
        rawScore !== null && Number.isFinite(rawScore) ? rawScore : null,
    });
  }
  const seen = new Set();
  return result
    .filter((item) => {
      if (seen.has(item.index)) return false;
      seen.add(item.index);
      return true;
    })
    .sort((a, b) => a.index - b.index);
}

/** 生成来源锚点 id；key 只保留安全字符，保证 HTML id 唯一且可寻址。 */
export function citationAnchorId(key, index) {
  const safeKey = String(key || "msg")
    .replace(/[^A-Za-z0-9_-]+/g, "-")
    .replace(/^-+|-+$/g, "");
  return `citation-${safeKey || "msg"}-${index}`;
}

/**
 * 把文本按 `[n]` 标记拆成 token；只有存在于 validIndices 的编号才转为引用。
 * @param {string} text
 * @param {Iterable<number>} validIndices
 * @returns {Array<{type: "text", value: string} | {type: "citation", value: string, index: number}>}
 */
export function splitCitationText(text, validIndices) {
  if (typeof text !== "string" || !text) return [];
  const valid = validIndices instanceof Set ? validIndices : new Set(validIndices || []);
  if (!valid.size) return [{ type: "text", value: text }];
  const tokens = [];
  const pattern = /\[(\d+)\]/g;
  let last = 0;
  let match;
  while ((match = pattern.exec(text)) !== null) {
    const index = Number(match[1]);
    if (!valid.has(index)) continue;
    if (match.index > last) {
      tokens.push({ type: "text", value: text.slice(last, match.index) });
    }
    tokens.push({ type: "citation", value: match[0], index });
    last = match.index + match[0].length;
  }
  if (!tokens.length) return [{ type: "text", value: text }];
  if (last < text.length) tokens.push({ type: "text", value: text.slice(last) });
  return tokens;
}

function isSkippedElement(element) {
  if (!element || typeof element.closest !== "function") return false;
  return Boolean(
    element.closest("a, code, pre, script, style, textarea, button")
  );
}

/**
 * 在渲染后的 Markdown 容器中把 `[n]` 文本替换为来源跳转链接。
 * 只处理文本节点，跳过已有链接与代码块；返回新增链接数量。
 */
export function enhanceCitationMarkers(root, { citationKey = "msg", citations = [] } = {}) {
  if (!root || typeof document === "undefined") return 0;
  const indices = new Set(
    normalizeCitations(citations).map((item) => item.index)
  );
  if (!indices.size) return 0;
  if (typeof document.createTreeWalker !== "function") return 0;

  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, null);
  const textNodes = [];
  let current = walker.nextNode();
  while (current) {
    textNodes.push(current);
    current = walker.nextNode();
  }

  let added = 0;
  for (const node of textNodes) {
    const value = node.nodeValue || "";
    if (!value.includes("[")) continue;
    if (isSkippedElement(node.parentElement)) continue;
    const tokens = splitCitationText(value, indices);
    if (!tokens.some((token) => token.type === "citation")) continue;
    const fragment = document.createDocumentFragment();
    for (const token of tokens) {
      if (token.type === "text") {
        fragment.appendChild(document.createTextNode(token.value));
        continue;
      }
      const link = document.createElement("a");
      link.className = "citation-link";
      link.href = `#${citationAnchorId(citationKey, token.index)}`;
      link.dataset.citationIndex = String(token.index);
      link.setAttribute("aria-label", `跳转到来源 ${token.index}`);
      link.textContent = token.value;
      fragment.appendChild(link);
      added += 1;
    }
    node.parentNode?.replaceChild(fragment, node);
  }
  return added;
}

/** 滚动并聚焦来源锚点，短暂高亮；找不到目标返回 null。 */
export function jumpToCitation(anchorId, doc = typeof document !== "undefined" ? document : null) {
  if (!doc || !anchorId) return null;
  const target = doc.getElementById(anchorId);
  if (!target) return null;
  if (typeof target.scrollIntoView === "function") {
    target.scrollIntoView({ behavior: "smooth", block: "center" });
  }
  if (typeof target.focus === "function") {
    if (!target.hasAttribute("tabindex")) target.setAttribute("tabindex", "-1");
    try {
      target.focus({ preventScroll: true });
    } catch {
      target.focus();
    }
  }
  target.classList.add("citation-highlight");
  if (typeof setTimeout === "function") {
    setTimeout(() => target.classList.remove("citation-highlight"), 1600);
  }
  return target;
}

/** 容器点击委托：命中 `.citation-link` 时跳转并阻止 hash 导航。 */
export function handleCitationClick(event, doc = typeof document !== "undefined" ? document : null) {
  const target = event && event.target;
  if (!target || typeof target.closest !== "function") return false;
  const link = target.closest("a.citation-link");
  if (!link) return false;
  if (event.preventDefault) event.preventDefault();
  const href = link.getAttribute("href") || "";
  const anchorId = href.startsWith("#") ? href.slice(1) : "";
  if (anchorId) jumpToCitation(anchorId, doc);
  return true;
}
