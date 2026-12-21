"""drop residual cost estimation columns and llm_prices table

Revision ID: a4b5c6d7e8f9
Revises: f2b3c4d5e6a7
Create Date: 2026-12-22

清理早期原型版本在建库时创建的计费残留：llm_usage.cost_usd、
usage_quotas.cost_limit_usd 与 llm_prices 表（仅统计 token，不估算费用）。
使用 IF EXISTS，兼容全新库（新迁移链不再创建这些对象）。
"""

from collections.abc import Sequence

from alembic import op

revision: str = "a4b5c6d7e8f9"
down_revision: str | Sequence[str] | None = "f2b3c4d5e6a7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("DROP TABLE IF EXISTS llm_prices")
    op.execute("ALTER TABLE llm_usage DROP COLUMN IF EXISTS cost_usd")
    op.execute("ALTER TABLE usage_quotas DROP COLUMN IF EXISTS cost_limit_usd")


def downgrade() -> None:
    # 计费功能已移除，回滚不重新创建费用列/单价表（数据不可恢复）。
    pass
