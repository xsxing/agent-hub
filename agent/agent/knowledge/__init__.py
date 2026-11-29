"""知识库与 RAG：文档入库、pgvector 检索、会话绑定与 search_knowledge 工具。

embedding 是可选外部依赖：未配置/不可达时知识库接口返回 503，平台启动不连接。
"""
