// 模型选项 store：全局配置是否可用 + 模型/思考等级选项。
//
// - optionsModels：来自 GET /api/model-config/options（登录用户可读；未配置时为空）。
// - pulledModels：管理员在 /settings 点"测试连接"后从供应商拉到的完整列表，
//   仅存在于本次 SPA 会话，供会话切换控件提供更多模型选项。
//   刷新页面后回落到 optionsModels（后端只持久化当前选中的一个模型）。
import { defineStore } from "pinia";
import { getModelOptions } from "../api/model";

const FALLBACK_EFFORTS = ["low", "high", "max"];

export const useModelStore = defineStore("model", {
  state: () => ({
    loaded: false,
    configured: false,
    globalModel: "",
    globalEffort: "",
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
      this.loaded = true;
      return data;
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
  },
});
