// 发送前会话引用预览：草稿中的 @session:<id> 或自定义消息选择变化时，
// 调用后端同一套解析/裁剪逻辑，展示实际会注入的消息、字符数、token 与截断状态。
import { computed, ref, watch } from "vue";
import { extractSessionRefs } from "../fileMention";
import { previewSessionRefs } from "../api/agent";

export function useSessionRefPreview({
  agent,
  draft,
  sessionId,
  workspaceId,
  selections,
}) {
  const references = ref([]);
  const loading = ref(false);
  const error = ref("");
  let token = 0;

  function selectionsFor(ids) {
    const map = {};
    const current = selections && selections.value ? selections.value : {};
    for (const id of ids) {
      const selected = current[id];
      if (Array.isArray(selected) && selected.length) map[id] = [...selected];
    }
    return map;
  }

  const draftSessionRefIds = computed(() => extractSessionRefs(draft.value));

  async function refresh() {
    const ids = draftSessionRefIds.value;
    const currentToken = ++token;
    if (!ids.length) {
      references.value = [];
      loading.value = false;
      error.value = "";
      return;
    }
    loading.value = true;
    error.value = "";
    try {
      const payload = {
        session_id: sessionId.value || undefined,
        workspace_id: workspaceId.value || undefined,
        session_refs: ids,
      };
      const selected = selectionsFor(ids);
      if (Object.keys(selected).length) payload.session_ref_messages = selected;
      const data = await previewSessionRefs(agent.value, payload);
      if (currentToken !== token) return;
      references.value = Array.isArray(data && data.references) ? data.references : [];
    } catch (err) {
      if (currentToken !== token) return;
      references.value = [];
      error.value = err && err.message ? err.message : "引用预览加载失败";
    } finally {
      if (currentToken === token) loading.value = false;
    }
  }

  watch(
    () => [
      draftSessionRefIds.value.join(","),
      JSON.stringify(selections && selections.value ? selections.value : {}),
      sessionId.value,
      workspaceId.value,
    ],
    () => {
      refresh();
    },
    { immediate: true }
  );

  return { draftSessionRefIds, references, loading, error, refresh };
}
