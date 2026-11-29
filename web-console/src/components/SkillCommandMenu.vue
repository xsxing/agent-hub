<script setup>
// `/` 技能自动补全菜单：由 useSkillCommand 提供 open / filteredSkills，
// 本组件只负责渲染并在选中时 emit("select", skill)。
// 使用 mousedown 而非 click：避免 textarea 先失焦导致菜单被移除、click 丢失。
const props = defineProps({
  open: { type: Boolean, default: false },
  skills: { type: Array, default: () => [] },
});

const emit = defineEmits(["select"]);

function pick(skill) {
  if (!skill) return;
  emit("select", skill);
}
</script>

<template>
  <div v-if="open" class="skill-command-menu" role="listbox" aria-label="技能自动补全">
    <div v-if="skills.length === 0" class="menu-empty">没有匹配的技能</div>
    <button
      v-for="skill in skills"
      :key="skill.id"
      type="button"
      class="menu-item"
      role="option"
      @mousedown.prevent="pick(skill)"
      @click="pick(skill)"
    >
      <span class="menu-name">{{ skill.title || skill.name }}</span>
      <span class="menu-badge" :class="{ shared: skill.shared }">
        {{ skill.shared ? "共享" : "私有" }}
      </span>
      <span class="menu-desc">{{ skill.description || "无描述" }}</span>
    </button>
  </div>
</template>

<style scoped>
.skill-command-menu {
  max-height: 240px;
  overflow-y: auto;
  margin-bottom: 6px;
  padding: 4px;
  border: 1px solid #d0d3d9;
  border-radius: 8px;
  background: #fff;
  box-shadow: 0 -4px 16px rgba(15, 23, 42, 0.1);
  flex-shrink: 0;
}

.menu-empty {
  padding: 10px;
  text-align: center;
  color: #8a919f;
  font-size: 13px;
}

.menu-item {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 6px;
  width: 100%;
  padding: 7px 8px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  text-align: left;
  cursor: pointer;
}

.menu-item:hover {
  background: #f5f6f8;
}

.menu-name {
  color: #374151;
  font-size: 13px;
  font-weight: 600;
}

.menu-badge {
  padding: 0 6px;
  border: 1px solid #e5e7eb;
  border-radius: 999px;
  color: #8a919f;
  font-size: 11px;
  line-height: 18px;
}

.menu-badge.shared {
  border-color: #c7d7ff;
  color: #3370ff;
}

.menu-desc {
  flex-basis: 100%;
  color: #8a919f;
  font-size: 12px;
  line-height: 1.4;
}
</style>
