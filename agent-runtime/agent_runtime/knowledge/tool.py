"""运行时知识库工具：search_knowledge（全异步）。

只检索 ``ToolContext.extra["kb_ids"]`` 里的知识库；该集合由服务端根据会话绑定
校验后写入，模型参数不能扩大范围。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..extensions import get_session_factory
from ..framework.config import Settings
from ..framework.models import Observation, ToolSpec
from ..framework.tools import ToolContext
from ..prompt_security import wrap_data
from .embeddings import get_provider
from .models import KnowledgeBase
from .rerank import get_reranker
from .retrieval import format_citations, search
from .service import KnowledgeError


@asynccontextmanager
async def _session_scope(ctx: ToolContext) -> AsyncIterator[AsyncSession]:
    if ctx.db_session is not None:
        yield ctx.db_session
        return
    async with get_session_factory()() as owned:
        yield owned


def _settings(ctx: ToolContext) -> Settings:
    return ctx.settings if ctx.settings is not None else Settings.from_env()


class KnowledgeToolSource:
    name = "knowledge"

    async def list_specs(self, ctx: ToolContext) -> list[ToolSpec]:
        kb_ids = ctx.extra.get("kb_ids") or []
        names: list[str] = []
        if kb_ids:
            async with _session_scope(ctx) as session:
                rows = (
                    await session.scalars(select(KnowledgeBase).where(KnowledgeBase.id.in_(kb_ids)))
                ).all()
            names = [row.name for row in rows]
        suffix = f"当前会话可检索：{'、'.join(names)}。" if names else ""
        return [
            ToolSpec(
                name="search_knowledge",
                description=(
                    "在会话绑定的知识库中做语义检索，返回带编号的原文片段。"
                    "回答政策、产品文档、资料类问题时先调用它，不要编造。" + suffix
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "检索问题"},
                        "top_k": {
                            "type": "integer",
                            "description": "返回片段数，1-10，默认 5",
                        },
                        "kb_id": {
                            "type": "string",
                            "description": "可选：只在某个已绑定知识库中检索",
                        },
                    },
                    "required": ["query"],
                },
                source=self.name,
            )
        ]

    async def execute(
        self, spec: ToolSpec, arguments: dict[str, Any], ctx: ToolContext
    ) -> Observation:
        if spec.name != "search_knowledge":
            return Observation(ok=False, text=f"未知工具: {spec.name}")
        kb_ids = ctx.extra.get("kb_ids") or []
        if not kb_ids:
            return Observation(ok=False, text="当前会话没有绑定知识库")
        query = arguments.get("query")
        if not isinstance(query, str) or not query.strip():
            return Observation(ok=False, text="query 必须是非空字符串")
        kb_id = arguments.get("kb_id")
        if kb_id is not None and not isinstance(kb_id, str):
            return Observation(ok=False, text="kb_id 必须是字符串")

        settings = _settings(ctx)
        provider = get_provider(ctx.app_config, settings)
        reranker = get_reranker(ctx.app_config, settings)
        async with _session_scope(ctx) as session:
            try:
                chunks, retrieval = await search(
                    session,
                    query,
                    list(kb_ids),
                    settings,
                    provider,
                    top_k=arguments.get("top_k"),
                    kb_id=kb_id,
                    reranker=reranker,
                )
            except KnowledgeError as exc:
                return Observation(ok=False, text=str(exc))
        if not chunks:
            return Observation(ok=False, text="知识库中没有找到相关内容")
        return Observation(
            ok=True,
            # 检索片段属于不可信数据，统一封装后再进入模型上下文；编号/文件名/相关度保持不变。
            text=wrap_data(
                format_citations(chunks),
                source="knowledge",
                trust="untrusted",
                attrs={"count": len(chunks)},
            ),
            data={"chunks": chunks},
            meta={"chunks": chunks, "retrieval": retrieval},
        )
