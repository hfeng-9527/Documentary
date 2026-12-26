"""v0.3：Jellyfin 媒体库条目缓存与未匹配人工绑定/忽略记忆表

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-26
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "jellyfin_item",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("jellyfin_id", sa.String(length=64), nullable=False),
        sa.Column("item_type", sa.String(length=16), nullable=False),
        sa.Column("name", sa.String(length=500), nullable=False),
        sa.Column("original_title", sa.String(length=500), nullable=True),
        sa.Column("overview", sa.Text(), nullable=True),
        sa.Column("year", sa.Integer(), nullable=True),
        sa.Column("parent_jellyfin_id", sa.String(length=64), nullable=True),
        sa.Column("season_number", sa.Integer(), nullable=True),
        sa.Column("episode_number", sa.Integer(), nullable=True),
        sa.Column("tmdb_id", sa.String(length=32), nullable=True),
        sa.Column("imdb_id", sa.String(length=32), nullable=True),
        sa.Column("path", sa.String(length=1000), nullable=True),
        sa.Column("entity_type", sa.String(length=10), nullable=True),
        sa.Column("entity_id", sa.Integer(), nullable=True),
        sa.Column("match_method", sa.String(length=12), nullable=True),
        sa.Column("ignored", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("present", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("synced_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("jellyfin_id"),
    )
    op.create_index("ix_jellyfin_item_jellyfin_id", "jellyfin_item", ["jellyfin_id"], unique=False)
    op.create_index(
        "ix_jellyfin_item_parent_jellyfin_id",
        "jellyfin_item",
        ["parent_jellyfin_id"],
        unique=False,
    )
    op.create_index(
        "ix_jellyfin_item_entity",
        "jellyfin_item",
        ["entity_type", "entity_id"],
        unique=False,
    )
    op.create_index(
        "ix_jellyfin_item_match_method", "jellyfin_item", ["match_method"], unique=False
    )
    op.create_index("ix_jellyfin_item_ignored", "jellyfin_item", ["ignored"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_jellyfin_item_ignored", table_name="jellyfin_item")
    op.drop_index("ix_jellyfin_item_match_method", table_name="jellyfin_item")
    op.drop_index("ix_jellyfin_item_entity", table_name="jellyfin_item")
    op.drop_index("ix_jellyfin_item_parent_jellyfin_id", table_name="jellyfin_item")
    op.drop_index("ix_jellyfin_item_jellyfin_id", table_name="jellyfin_item")
    op.drop_table("jellyfin_item")
