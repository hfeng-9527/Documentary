"""v0.3.4：单集跟踪收录状态（按集管理系列支持单集待审核/已收录/已排除）

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-26
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 仅原位加列，不触碰 title 表，完整保留 title_fts 触发器
    op.execute("ALTER TABLE episode ADD COLUMN tracking_status VARCHAR(10)")
    # 存量数据回填：仅对 per_episode=1 的按集管理系列初始化单集收录态
    # 已有片源或已计划下载（have/planned）自动归为 included，其余归为 pending
    op.execute(
        """
        UPDATE episode
        SET tracking_status = CASE
            WHEN library_status IN ('have', 'planned') THEN 'included'
            ELSE 'pending'
        END
        WHERE season_id IN (
            SELECT s.id
            FROM season s
            JOIN title t ON s.title_id = t.id
            JOIN series_watch sw ON t.series_watch_id = sw.id
            WHERE sw.per_episode = 1
        )
        """
    )


def downgrade() -> None:
    op.execute("ALTER TABLE episode DROP COLUMN tracking_status")
