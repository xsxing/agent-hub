// 对话流滚动跟随：用户停在底部时自动跟随流式输出；主动上翻后暂停自动滚动，
// 等用户滚回底部或点击「回到最新」再恢复。聊天页与简历工作台共用。
import { nextTick, onUnmounted, ref, watch } from "vue";

export function useStickyScroll({ listEl, source, resetKey, threshold = 48 }) {
  // 是否处于自动跟随（接近底部）
  const following = ref(true);
  // 是否展示「回到最新」按钮（用户离开底部）
  const showJump = ref(false);

  let attached = null;

  function nearBottom(el) {
    if (!el) return true;
    const distance = el.scrollHeight - el.scrollTop - el.clientHeight;
    return distance <= threshold;
  }

  function handleScroll() {
    const el = listEl && listEl.value;
    if (!el) return;
    const near = nearBottom(el);
    following.value = near;
    showJump.value = !near;
  }

  function attach() {
    const el = listEl && listEl.value;
    if (attached === el) return;
    if (attached) attached.removeEventListener("scroll", handleScroll);
    attached = el;
    if (el) el.addEventListener("scroll", handleScroll, { passive: true });
  }

  function scrollToBottom({ smooth = false } = {}) {
    const el = listEl && listEl.value;
    if (!el) return;
    following.value = true;
    showJump.value = false;
    if (smooth && typeof el.scrollTo === "function") {
      el.scrollTo({ top: el.scrollHeight, behavior: "smooth" });
    } else {
      el.scrollTop = el.scrollHeight;
    }
  }

  function jumpToLatest() {
    scrollToBottom();
  }

  watch(
    listEl,
    () => {
      attach();
    },
    { immediate: true }
  );

  if (source) {
    watch(
      source,
      async () => {
        if (!following.value) return;
        await nextTick();
        if (!following.value) return;
        scrollToBottom();
      },
      { immediate: true }
    );
  }

  if (resetKey) {
    watch(
      resetKey,
      async () => {
        following.value = true;
        showJump.value = false;
        await nextTick();
        scrollToBottom();
      },
      { immediate: true }
    );
  }

  onUnmounted(() => {
    if (attached) attached.removeEventListener("scroll", handleScroll);
    attached = null;
  });

  return {
    following,
    showJump,
    scrollToBottom,
    jumpToLatest,
    handleScroll,
  };
}
