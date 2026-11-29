<script setup>
// 技能页：上传 SKILL.md / zip，查看详情与附属资源，管理员发布共享。
import { computed, onMounted, ref } from "vue";
import { useAuthStore } from "../stores/auth";
import { renderMarkdown } from "../markdown";
import {
  deleteSkill,
  forkSkill,
  getSkill,
  getSkillFile,
  listSkills,
  publishSkill,
  uploadSkill,
} from "../api/skills";

const auth = useAuthStore();
const isAdmin = computed(() => auth.user?.role === "admin");

const skills = ref([]);
const loading = ref(true);
const errorMessage = ref("");
const uploading = ref(false);
const replaceExisting = ref(false);
const fileInput = ref(null);

const detail = ref(null);
const detailLoading = ref(false);
const fileContent = ref(null);

const mine = computed(() => skills.value.filter((skill) => skill.owned));
const shared = computed(() => skills.value.filter((skill) => skill.shared));
const others = computed(() =>
  skills.value.filter((skill) => !skill.owned && !skill.shared)
);

async function load() {
  loading.value = true;
  errorMessage.value = "";
  try {
    const data = await listSkills();
    skills.value = Array.isArray(data) ? data : [];
  } catch (error) {
    errorMessage.value = error && error.message ? error.message : "加载技能失败";
  } finally {
    loading.value = false;
  }
}

function pickFile() {
  fileInput.value?.click();
}

async function onFile(event) {
  const file = event.target.files && event.target.files[0];
  event.target.value = "";
  if (!file) return;
  uploading.value = true;
  errorMessage.value = "";
  try {
    await uploadSkill(file, { replace: replaceExisting.value });
    await load();
  } catch (error) {
    errorMessage.value = error && error.message ? error.message : "上传失败";
  } finally {
    uploading.value = false;
  }
}

async function openDetail(skill) {
  detailLoading.value = true;
  fileContent.value = null;
  try {
    detail.value = await getSkill(skill.id);
  } catch (error) {
    errorMessage.value = error && error.message ? error.message : "读取技能失败";
  } finally {
    detailLoading.value = false;
  }
}

function closeDetail() {
  detail.value = null;
  fileContent.value = null;
}

async function openFile(file) {
  try {
    const data = await getSkillFile(detail.value.id, file.path);
    fileContent.value = { path: data.path, content: data.content };
  } catch (error) {
    errorMessage.value = error && error.message ? error.message : "读取资源失败";
  }
}

async function removeSkill(skill) {
  if (!window.confirm(`删除技能「${skill.title || skill.name}」？`)) return;
  try {
    await deleteSkill(skill.id);
    if (detail.value && detail.value.id === skill.id) closeDetail();
    await load();
  } catch (error) {
    errorMessage.value = error && error.message ? error.message : "删除失败";
  }
}

async function publish(skill) {
  if (!window.confirm(`把「${skill.title || skill.name}」发布为共享技能？`)) return;
  try {
    await publishSkill(skill.id);
    await load();
  } catch (error) {
    errorMessage.value = error && error.message ? error.message : "发布失败";
  }
}

async function fork(skill) {
  try {
    await forkSkill(skill.id);
    await load();
  } catch (error) {
    errorMessage.value = error && error.message ? error.message : "复制失败";
  }
}

function badge(skill) {
  return skill.shared ? "共享" : "私有";
}

onMounted(load);
</script>

<template>
  <main class="skills-page">
    <header class="skills-head">
      <div>
        <h1>技能</h1>
        <p class="sub">
          上传 SKILL.md 或 zip 技能包，在助手会话里选择后加载。技能正文会作为操作指引注入 agent。
        </p>
      </div>
      <div class="uploader">
        <label class="replace">
          <input v-model="replaceExisting" type="checkbox" />
          同名覆盖
        </label>
        <input
          ref="fileInput"
          class="file-input"
          type="file"
          accept=".md,.zip"
          @change="onFile"
        />
        <button
          type="button"
          class="btn btn-primary"
          :disabled="uploading"
          @click="pickFile"
        >
          {{ uploading ? "上传中…" : "上传技能" }}
        </button>
      </div>
    </header>

    <div v-if="errorMessage" class="error-bar" role="alert">{{ errorMessage }}</div>
    <div v-if="loading" class="hint">正在加载技能…</div>

    <template v-else>
      <section class="skill-section">
        <h2>我的技能 <span class="count">{{ mine.length }}</span></h2>
        <div v-if="mine.length === 0" class="hint">还没有上传技能。</div>
        <article v-for="skill in mine" :key="skill.id" class="skill-card">
          <div class="skill-main">
            <div class="skill-title">
              <strong>{{ skill.title || skill.name }}</strong>
              <code>{{ skill.name }}</code>
              <span class="badge">{{ badge(skill) }}</span>
              <span v-if="skill.status === 'disabled'" class="badge disabled">已停用</span>
            </div>
            <p class="skill-desc">{{ skill.description }}</p>
          </div>
          <div class="skill-actions">
            <button type="button" class="btn btn-secondary" @click="openDetail(skill)">查看</button>
            <button
              v-if="isAdmin && !skill.shared && skill.status === 'active'"
              type="button"
              class="btn btn-secondary"
              @click="publish(skill)"
            >
              发布共享
            </button>
            <button type="button" class="btn btn-secondary danger" @click="removeSkill(skill)">
              删除
            </button>
          </div>
        </article>
      </section>

      <section class="skill-section">
        <h2>共享技能 <span class="count">{{ shared.length }}</span></h2>
        <div v-if="shared.length === 0" class="hint">暂无共享技能。</div>
        <article v-for="skill in shared" :key="skill.id" class="skill-card">
          <div class="skill-main">
            <div class="skill-title">
              <strong>{{ skill.title || skill.name }}</strong>
              <code>{{ skill.name }}</code>
              <span class="badge shared">共享</span>
            </div>
            <p class="skill-desc">{{ skill.description }}</p>
          </div>
          <div class="skill-actions">
            <button type="button" class="btn btn-secondary" @click="openDetail(skill)">查看</button>
            <button type="button" class="btn btn-secondary" @click="fork(skill)">复制到我的</button>
            <button
              v-if="isAdmin"
              type="button"
              class="btn btn-secondary danger"
              @click="removeSkill(skill)"
            >
              删除
            </button>
          </div>
        </article>
      </section>

      <section v-if="isAdmin && others.length" class="skill-section">
        <h2>其他用户的私有技能 <span class="count">{{ others.length }}</span></h2>
        <article v-for="skill in others" :key="skill.id" class="skill-card">
          <div class="skill-main">
            <div class="skill-title">
              <strong>{{ skill.title || skill.name }}</strong>
              <code>{{ skill.name }}</code>
              <span class="badge">私有</span>
            </div>
            <p class="skill-desc">{{ skill.description }}</p>
          </div>
          <div class="skill-actions">
            <button type="button" class="btn btn-secondary" @click="openDetail(skill)">查看</button>
            <button
              v-if="skill.status === 'active'"
              type="button"
              class="btn btn-secondary"
              @click="publish(skill)"
            >
              发布共享
            </button>
            <button type="button" class="btn btn-secondary danger" @click="removeSkill(skill)">
              删除
            </button>
          </div>
        </article>
      </section>
    </template>

    <div v-if="detail || detailLoading" class="drawer-backdrop" @click.self="closeDetail">
      <aside class="drawer">
        <header class="drawer-head">
          <div>
            <h2>{{ detail ? detail.title || detail.name : "加载中…" }}</h2>
            <p v-if="detail" class="sub">{{ detail.name }} · {{ badge(detail) }}</p>
          </div>
          <button type="button" class="btn btn-secondary" @click="closeDetail">关闭</button>
        </header>
        <div v-if="detailLoading" class="hint">正在读取…</div>
        <template v-else-if="detail">
          <p class="skill-desc">{{ detail.description }}</p>
          <p v-if="detail.when_to_use" class="when">适用：{{ detail.when_to_use }}</p>
          <div class="body markdown" v-html="renderMarkdown(detail.body)"></div>
          <h3>附属资源</h3>
          <div v-if="!detail.files || detail.files.length === 0" class="hint">无</div>
          <div v-else class="file-list">
            <button
              v-for="file in detail.files"
              :key="file.path"
              type="button"
              class="btn btn-secondary file"
              @click="openFile(file)"
            >
              {{ file.path }}（{{ file.size }} 字节）
            </button>
          </div>
          <pre v-if="fileContent" class="file-content">{{ fileContent.path }}

{{ fileContent.content }}</pre>
        </template>
      </aside>
    </div>
  </main>
</template>

<style scoped>
.skills-page {
  max-width: 960px;
  margin: 0 auto;
  padding: 18px 16px 40px;
}

.skills-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 16px;
}

.skills-head h1 {
  font-size: 18px;
  font-weight: 600;
}

.sub {
  margin-top: 4px;
  color: #8a919f;
  font-size: 12px;
  line-height: 1.5;
}

.uploader {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-shrink: 0;
}

.file-input {
  display: none;
}

.replace {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  color: #6b7280;
  font-size: 12px;
}

.skill-section {
  margin-top: 22px;
}

.skill-section h2 {
  font-size: 14px;
  font-weight: 600;
  margin-bottom: 8px;
}

.count {
  margin-left: 4px;
  color: #8a919f;
  font-weight: 400;
  font-size: 12px;
}

.skill-card {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  padding: 12px 14px;
  margin-bottom: 8px;
  border: 1px solid #e5e7eb;
  border-radius: 8px;
  background: #fff;
}

.skill-main {
  min-width: 0;
}

.skill-title {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.skill-title code {
  color: #8a919f;
  font-size: 12px;
}

.badge {
  padding: 1px 6px;
  border-radius: 999px;
  background: #eef2ff;
  color: #4f46e5;
  font-size: 11px;
}

.badge.shared {
  background: #ecfdf3;
  color: #027a48;
}

.badge.disabled {
  background: #f3f4f6;
  color: #6b7280;
}

.skill-desc {
  margin-top: 4px;
  color: #4b5563;
  font-size: 13px;
  line-height: 1.5;
}

.skill-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  flex-shrink: 0;
}

.skill-actions .btn,
.file-list .btn {
  padding: 4px 10px;
  font-size: 12px;
}

.danger {
  color: #b42318;
  border-color: #f5c2c7;
}

.hint {
  text-align: center;
  color: #8a919f;
  font-size: 13px;
  padding: 14px 0;
}

.error-bar {
  margin: 8px 0;
  padding: 8px 12px;
  border: 1px solid #f5c2c7;
  border-radius: 6px;
  background: #fdf0f1;
  color: #b42318;
  font-size: 13px;
}

.drawer-backdrop {
  position: fixed;
  inset: 0;
  z-index: 50;
  display: flex;
  justify-content: flex-end;
  background: rgba(15, 23, 42, 0.3);
}

.drawer {
  width: min(560px, 100%);
  height: 100%;
  overflow-y: auto;
  padding: 18px 20px 40px;
  background: #fff;
  box-shadow: -8px 0 30px rgba(15, 23, 42, 0.18);
}

.drawer-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 12px;
}

.drawer-head h2 {
  font-size: 16px;
  font-weight: 600;
}

.when {
  margin-top: 4px;
  color: #8a919f;
  font-size: 12px;
}

.body {
  margin: 14px 0;
  padding: 12px;
  border: 1px solid #eef0f3;
  border-radius: 8px;
  background: #fafbfc;
  font-size: 13px;
  line-height: 1.65;
  overflow-wrap: anywhere;
}

.file-list {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 6px;
}

.file-content {
  margin-top: 12px;
  padding: 12px;
  max-height: 320px;
  overflow: auto;
  border-radius: 8px;
  background: #0f172a;
  color: #e2e8f0;
  font-size: 12px;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
</style>
