import { describe, expect, it } from "vitest";
import { defineComponent, h, nextTick, ref } from "vue";
import { mount } from "@vue/test-utils";
import { useStickyScroll } from "./useStickyScroll";

function mountScroll() {
  const listEl = ref(null);
  const content = ref("a");
  const resetKey = ref("s1");
  let api = null;
  const Comp = defineComponent({
    setup() {
      api = useStickyScroll({
        listEl,
        source: () => [content.value.length],
        resetKey,
      });
      return () =>
        h("div", { class: "wrap" }, [
          h("div", { ref: listEl, class: "list" }, [content.value]),
          api.showJump.value ? h("button", { class: "jump", onClick: api.jumpToLatest }, "↓ 回到最新") : null,
        ]);
    },
  });
  const wrapper = mount(Comp);
  const el = wrapper.find(".list").element;
  let scrollHeight = 1000;
  let clientHeight = 200;
  let scrollTop = 800;
  Object.defineProperty(el, "scrollHeight", { get: () => scrollHeight, configurable: true });
  Object.defineProperty(el, "clientHeight", { get: () => clientHeight, configurable: true });
  Object.defineProperty(el, "scrollTop", {
    get: () => scrollTop,
    set: (value) => {
      scrollTop = value;
    },
    configurable: true,
  });
  return {
    wrapper,
    api,
    el,
    content,
    resetKey,
    setScrollHeight: (value) => {
      scrollHeight = value;
    },
    setScrollTop: (value) => {
      scrollTop = value;
    },
    getScrollTop: () => scrollTop,
  };
}

describe("useStickyScroll", () => {
  it("follows streaming output while at bottom", async () => {
    const { api, content, el, setScrollHeight, getScrollTop } = mountScroll();
    await nextTick();
    setScrollHeight(1200);
    content.value = "abcdef";
    await nextTick();
    await nextTick();
    expect(getScrollTop()).toBe(1200);
    expect(api.showJump.value).toBe(false);
    expect(el).toBeTruthy();
  });

  it("pauses after user scrolls up and shows jump button", async () => {
    const { api, content, el, setScrollHeight, setScrollTop, getScrollTop } = mountScroll();
    await nextTick();
    setScrollTop(100);
    el.dispatchEvent(new Event("scroll"));
    await nextTick();
    expect(api.following.value).toBe(false);
    expect(api.showJump.value).toBe(true);
    setScrollHeight(1500);
    content.value = "abcdefgh";
    await nextTick();
    expect(getScrollTop()).toBe(100);
  });

  it("does not jump to bottom after content finishes while scrolled up", async () => {
    const { api, content, getScrollTop, el, setScrollTop } = mountScroll();
    await nextTick();
    setScrollTop(50);
    el.dispatchEvent(new Event("scroll"));
    content.value = "long answer";
    await nextTick();
    await nextTick();
    expect(getScrollTop()).toBe(50);
    expect(api.showJump.value).toBe(true);
  });

  it("restores following on manual scroll to bottom", async () => {
    const { api, content, el, setScrollTop, getScrollTop, setScrollHeight } = mountScroll();
    await nextTick();
    setScrollTop(50);
    el.dispatchEvent(new Event("scroll"));
    expect(api.following.value).toBe(false);
    setScrollTop(800);
    el.dispatchEvent(new Event("scroll"));
    await nextTick();
    expect(api.following.value).toBe(true);
    expect(api.showJump.value).toBe(false);
    setScrollHeight(1300);
    content.value = "more";
    await nextTick();
    await nextTick();
    expect(getScrollTop()).toBe(1300);
  });

  it("jumps to latest and resumes following on button click", async () => {
    const { wrapper, api, content, el, setScrollTop, getScrollTop } = mountScroll();
    await nextTick();
    setScrollTop(50);
    el.dispatchEvent(new Event("scroll"));
    await nextTick();
    expect(wrapper.find(".jump").exists()).toBe(true);
    await wrapper.find(".jump").trigger("click");
    await nextTick();
    expect(getScrollTop()).toBe(1000);
    expect(api.following.value).toBe(true);
    expect(wrapper.find(".jump").exists()).toBe(false);
    content.value = "tail";
    await nextTick();
    expect(getScrollTop()).toBe(1000);
  });

  it("resets to bottom following when session changes", async () => {
    const { api, el, setScrollTop, resetKey, getScrollTop } = mountScroll();
    await nextTick();
    setScrollTop(50);
    el.dispatchEvent(new Event("scroll"));
    expect(api.following.value).toBe(false);
    resetKey.value = "s2";
    await nextTick();
    await nextTick();
    expect(api.following.value).toBe(true);
    expect(api.showJump.value).toBe(false);
    expect(getScrollTop()).toBe(1000);
  });
});
