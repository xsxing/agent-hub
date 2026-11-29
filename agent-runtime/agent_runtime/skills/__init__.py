"""用户上传的技能（SKILL.md 指令包）的存储、解析与加载。

本包只负责技能本身；会话绑定与运行时注入由 :mod:`agent_runtime.skills.runtime`
和 :mod:`agent_runtime.app` 组合。包内模块不在 import 时访问 Flask 应用上下文。
"""
