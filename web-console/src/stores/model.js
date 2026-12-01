// 模型选项 store：全局配置是否可用 + 模型/思考等级选项。
//
// - optionsModels：来自 GET /api/model-config/options（登录用户可读；未配置时为空）。
// - pulledModels：管理员在 /settings 点"测试连接"后从供应商拉到的完整列表，
//   仅存在于本次 SPA 会话，供会话切换控件提供更多模型选项。
//   刷新页面后回落到 optionsModels（后端只持久化当前选中的一个模型）。
import { defineStore } from "pinia";
import { getModelOptions, getModelProviders } from "../api/model";

const FALLBACK_EFFORTS = ["low", "high", "max"];
// 预设目录拉取失败时的最小可用项：仍允许手填 base_url
const CUSTOM_PROVIDER = {
  id: "custom",
  name: "自定义",
  base_url: "",
  supports_effort: true,
  fallback_models: [],
};

export const useModelStore = defineStore("model", {
  state: () => ({
    loaded: false,
    configured: false,
    globalModel: "",
    globalEffort: "",
    provider: "custom",
    supportsEffort: true,
    providers: [CUSTOM_PROVIDER],
    optionsModels: [],
    pulledModels: [],
  }),
  getters: {
    /** 会话切换控件可选的模型：优先用拉取到的完整列表 */
    modelChoices(state) {
      return state.pulledModels.length ? state.pulledModels : state.optionsModels;
    },
    /** 全局默认的思考等级（空 = 模型默认） */
    defaultEffort(state) {
      return state.globalEffort || "";
    },
  },
  actions: {
    /** 读取全局配置摘要（含模型选项）。失败由调用方决定是否提示。 */
    async loadOptions() {
      const data = await getModelOptions();
      const models = data && Array.isArray(data.models) ? data.models : [];
      this.optionsModels = models;
      this.configured = !!(data && data.configured);
      // 后端单独给出当前全局模型；列表第一项只是候选之一
      this.globalModel = (data && data.model) || (models.length ? models[0].id : "");
      this.globalEffort = (data && data.reasoning_effort) || "";
      this.provider = (data && data.provider) || "custom";
      // 旧后端/未配置时缺字段，按"支持"处理，保持兼容
      this.supportsEffort = !(data && data.supports_effort === false);
      this.loaded = true;
      return data;
    },

    /** 读取供应商预设目录；失败时保留最小可用项（自定义），页面仍可手填 */
    async loadProviders() {
      try {
        const data = await getModelProviders();
        const providers = data && Array.isArray(data.providers) ? data.providers : [];
        this.providers = providers.length ? providers : [CUSTOM_PROVIDER];
      } catch {
        this.providers = [CUSTOM_PROVIDER];
      }
      return this.providers;
    },

    /** 管理员测试连接成功后写入完整模型列表 */
    setPulledModels(models) {
      this.pulledModels = Array.isArray(models) ? models : [];
    },

    /** 某模型声明的思考等级；只保留后端接受的 low/high/max，缺省时退化为固定三档 */
    effortLevelsFor(modelId) {
      const found = this.modelChoices.find((m) => m.id === modelId);
      if (found && Array.isArray(found.effort_levels)) {
        const allowed = found.effort_levels.filter((level) => FALLBACK_EFFORTS.includes(level));
        if (allowed.length) return allowed;
      }
      return FALLBACK_EFFORTS;
    },

    /** 某模型的上下文窗口；供应商未提供且非已知模型时返回 null */
    contextWindowFor(modelId) {
      const found = this.modelChoices.find((m) => m.id === modelId);
      const value = found && Number(found.context_window);
      return Number.isInteger(value) && value > 0 ? value : null;
    },
  },
});
