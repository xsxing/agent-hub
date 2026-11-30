"""简历工具：数据在 PostgreSQL 里，全部只作用于当前登录用户。"""

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from .auth import current_user
from .extensions import get_session_factory
from .models import Resume
from .tools import ToolError, tool


@tool(description="保存简历：同标题的已有简历会被整体更新（按用户隔离），返回保存后的完整简历")
async def save_resume(title: str, content: str) -> dict:
    user = current_user()
    statement = (
        insert(Resume)
        .values(
            user_id=user.id,
            title=title,
            content=content,
        )
        .on_conflict_do_update(
            index_elements=[Resume.user_id, Resume.title],
            set_={"content": content, "updated_at": func.now()},
        )
        .returning(Resume)
    )
    async with get_session_factory()() as session:
        resume = (await session.scalars(statement.execution_options(populate_existing=True))).one()
        await session.commit()
        return resume.as_dict()


@tool(description="当前登录用户的简历列表（最新更新的在前，不含全文），limit 为返回条数上限")
async def list_resumes(limit: int = 20) -> list:
    if not isinstance(limit, int) or isinstance(limit, bool) or limit <= 0:
        raise ToolError("limit 必须是正整数")
    user = current_user()
    query = (
        select(Resume)
        .where(Resume.user_id == user.id)
        .order_by(Resume.updated_at.desc(), Resume.id.desc())
        .limit(limit)
    )
    async with get_session_factory()() as session:
        resumes = (await session.scalars(query)).all()
        return [
            {key: value for key, value in resume.as_dict().items() if key != "content"}
            for resume in resumes
        ]


@tool(description="按编号取一份简历全文。只能取自己的简历（管理员除外），取不到时返回错误")
async def get_resume(resume_id: int) -> dict:
    user = current_user()
    async with get_session_factory()() as session:
        resume = await session.get(Resume, resume_id)
        if resume is None or (resume.user_id != user.id and user.role != "admin"):
            raise ToolError(f"简历不存在: {resume_id}")
        return resume.as_dict()


@tool(description="按编号删除一份简历。只能删自己的简历（管理员除外），返回被删的简历")
async def delete_resume(resume_id: int) -> dict:
    user = current_user()
    async with get_session_factory()() as session:
        resume = await session.get(Resume, resume_id)
        if resume is None or (resume.user_id != user.id and user.role != "admin"):
            raise ToolError(f"简历不存在: {resume_id}")
        deleted = resume.as_dict()
        await session.delete(resume)
        await session.commit()
        return deleted
