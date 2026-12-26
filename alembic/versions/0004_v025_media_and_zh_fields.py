"""v0.2.5：补齐作品横幅、季海报/简介、分集剧照及中文化来源预留字段

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-25
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 全部采用原生 ALTER TABLE ADD COLUMN，避免 SQLite 重建表导致 title_fts 触发器丢失
    op.execute("ALTER TABLE title ADD COLUMN backdrop_path VARCHAR(200)")
    op.execute("ALTER TABLE title ADD COLUMN zh_origin VARCHAR(12)")

    op.execute("ALTER TABLE season ADD COLUMN poster_path VARCHAR(200)")
    op.execute("ALTER TABLE season ADD COLUMN name_zh VARCHAR(300)")
    op.execute("ALTER TABLE season ADD COLUMN overview_en TEXT")
    op.execute("ALTER TABLE season ADD COLUMN overview_zh TEXT")

    op.execute("ALTER TABLE episode ADD COLUMN still_path VARCHAR(200)")
    op.execute("ALTER TABLE episode ADD COLUMN overview_zh TEXT")
    op.execute("ALTER TABLE episode ADD COLUMN zh_origin VARCHAR(12)")


def downgrade() -> None:
    op.execute("ALTER TABLE episode DROP COLUMN zh_origin")
    op.execute("ALTER TABLE episode DROP COLUMN overview_zh")
    op.execute("ALTER TABLE episode DROP COLUMN still_path")

    op.execute("ALTER TABLE season DROP COLUMN overview_zh")
    op.execute("ALTER TABLE season DROP COLUMN overview_en")
    op.execute("ALTER TABLE season DROP COLUMN name_zh")
    op.execute("ALTER TABLE season DROP COLUMN poster_path")

    op.execute("ALTER TABLE title DROP COLUMN zh_origin")
    op.execute("ALTER TABLE title DROP COLUMN backdrop_path")
