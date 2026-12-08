<script setup>
// 已加载技能标识：让用户一眼看到当前会话绑定了哪些技能。
// 同时显示技能标题与 `/name`，与输入框的 `/` 触发方式对应。
import { computed } from "vue";

const props = defineProps({
  skills: { type: Array, default: () => [] },
});

const list = computed(() => (Array.isArray(props.skills) ? props.skills : []));
</script>

<template>
  <div v-if="list.length" class="loaded-skills" role="status" aria-label="已加载技能">
    <span class="loaded-skills-label">已加载技能</span>
    <span
      v-for="skill in list"
      :key="skill.id || skill.name"
      class="loaded-skill-chip"
    >
      <strong class="loaded-skill-title">{{ skill.title || skill.name }}</strong>
      <code class="loaded-skill-name">/{{ skill.name }}</code>
    </span>
  </div>
</template>

<style scoped>
.loaded-skills {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  margin-bottom: 8px;
  padding: 6px 10px;
  border: 1px solid var(--brand-100, #dbe8ff);
  border-radius: 10px;
  background: var(--brand-50, #eef4ff);
  color: var(--brand-700, #1f4fc4);
  font-size: 12px;
  line-height: 1.5;
}

.loaded-skills-label {
  font-weight: 600;
}

.loaded-skill-chip {
  display: inline-flex;
  align-items: baseline;
  gap: 5px;
  padding: 1px 8px;
  border: 1px solid var(--brand-100, #dbe8ff);
  border-radius: 999px;
  background: #fff;
}

.loaded-skill-title {
  font-weight: 600;
  color: #374151;
}

.loaded-skill-name {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 11px;
  color: #5b6472;
}
</style>
