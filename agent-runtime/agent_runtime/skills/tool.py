"""运行时技能工具：load_skill / read_skill_file（全异步）。

工具只允许访问 ``ToolContext.extra["skill_ids"]`` 里的技能——该集合由服务端
根据会话绑定校验后写入，模型的参数不能扩大范围。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..extensions import get_session_factory
from ..framework.models import Observation, ToolSpec
from ..framework.tools import ToolContext
from ..prompt_security import wrap_data
from ..prompt_security.envelope import SKILL_NOTE
from .models import Skill
from .service import files_for, get_file

MAX_FILE_READ_BYTES = 32 * 1024


@asynccontextmanager
async def _session_scope(ctx: ToolContext) -> AsyncIterator[AsyncSession]:
    if ctx.db_session is not None:
        yield ctx.db_session
        return
    async with get_session_factory()() as owned:
        yield owned


class SkillToolSource:
    """把会话绑定技能暴露成模型可调用的两个只读工具。"""

    name = "skills"

    async def list_specs(self, ctx: ToolContext) -> list[ToolSpec]:
        return [
            ToolSpec(
                name="load_skill",
                description=(
                    "读取一个已绑定技能的完整说明。参数 name 是技能名称；"
                    "返回值包含正文和附属资源清单。"
                ),
                parameters={
                    "type": "object",
                    "properties": {"name": {"type": "string", "description": "技能名称"}},
                    "required": ["name"],
                },
                source=self.name,
            ),
            ToolSpec(
                name="read_skill_file",
                description=(
                    "读取已绑定技能的一个文本附属资源。"
                    "参数 skill 是技能名称，path 是 load_skill 返回的文件路径。"
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "skill": {"type": "string", "description": "技能名称"},
                        "path": {"type": "string", "description": "资源相对路径"},
                    },
                    "required": ["skill", "path"],
                },
                source=self.name,
            ),
        ]

    async def execute(
        self, spec: ToolSpec, arguments: dict[str, Any], ctx: ToolContext
    ) -> Observation:
        if spec.name == "load_skill":
            return await self._load(arguments, ctx)
        if spec.name == "read_skill_file":
            return await self._read_file(arguments, ctx)
        return Observation(ok=False, text=f"未知工具: {spec.name}")

    async def _allowed(self, ctx: ToolContext) -> list[Skill]:
        ids = ctx.extra.get("skill_ids") or []
        if not ids:
            return []
        async with _session_scope(ctx) as session:
            rows = list(
                (
                    await session.scalars(
                        select(Skill).where(Skill.id.in_(ids), Skill.status == "active")
                    )
                ).all()
            )
        order = {skill_id: index for index, skill_id in enumerate(ids)}
        rows.sort(key=lambda row: order.get(row.id, 0))
        return rows

    async def _find(self, ctx: ToolContext, name: Any) -> tuple[Skill | None, str]:
        if not isinstance(name, str) or not name.strip():
            return None, "技能名称必须是非空字符串"
        value = name.strip()
        for skill in await self._allowed(ctx):
            if skill.name == value:
                return skill, ""
        return None, f"未绑定技能: {value}"

    async def _load(self, arguments: dict[str, Any], ctx: ToolContext) -> Observation:
        skill, error = await self._find(ctx, arguments.get("name"))
        if skill is None:
            return Observation(ok=False, text=error)
        async with _session_scope(ctx) as session:
            files = await files_for(session, skill.id)
        if files:
            listing = "\n".join(f"- {row.path}（{row.size} 字节）" for row in files)
            suffix = f"\n\n附属资源：\n{listing}"
        else:
            suffix = "\n\n附属资源：无"
        return Observation(
            ok=True,
            text=wrap_data(
                skill.body + suffix,
                tag="skill",
                source="skill",
                trust="user_provided",
                attrs={"name": skill.name},
                note=SKILL_NOTE,
            ),
            source="skill",
            trust="user_provided",
        )

    async def _read_file(self, arguments: dict[str, Any], ctx: ToolContext) -> Observation:
        skill, error = await self._find(ctx, arguments.get("skill"))
        if skill is None:
            return Observation(ok=False, text=error)
        path = arguments.get("path")
        if not isinstance(path, str) or not path.strip():
            return Observation(ok=False, text="path 必须是非空字符串")
        async with _session_scope(ctx) as session:
            row = await get_file(session, skill.id, path.strip())
        if row is None:
            return Observation(ok=False, text=f"技能资源不存在: {path}")
        if row.size > MAX_FILE_READ_BYTES:
            return Observation(ok=False, text="技能资源过大，无法一次性读取")
        try:
            text = row.content.decode("utf-8")
        except UnicodeDecodeError:
            return Observation(ok=False, text="该资源不是 UTF-8 文本，无法读取")
        return Observation(
            ok=True,
            text=wrap_data(
                text,
                tag="skill",
                source="skill",
                trust="user_provided",
                attrs={"skill": skill.name, "path": path.strip()},
                note=SKILL_NOTE,
            ),
            source="skill",
            trust="user_provided",
        )
