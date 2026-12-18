"""v0.2：YouTube 频道/视频表、作品关联 channel_id、长青栏目单集主题表

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-18
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "channel",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("key", sa.String(length=60), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("youtube_channel_id", sa.String(length=40), nullable=True),
        sa.Column("uploads_playlist_id", sa.String(length=40), nullable=True),
        sa.Column("channel_type", sa.String(length=20), nullable=False),
        sa.Column("min_duration_min", sa.Integer(), nullable=False),
        sa.Column("default_themes", sa.JSON(), nullable=False),
        sa.Column("filters", sa.JSON(), nullable=False),
        sa.Column("auto_include", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("key"),
    )

    op.create_table(
        "youtube_video",
        sa.Column("title_id", sa.Integer(), nullable=False),
        sa.Column("video_id", sa.String(length=20), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("duration_sec", sa.Integer(), nullable=True),
        sa.Column("view_count", sa.Integer(), nullable=True),
        sa.Column("like_count", sa.Integer(), nullable=True),
        sa.Column("stats_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("youtube_category", sa.String(length=20), nullable=True),
        sa.Column("thumbnail_url", sa.String(length=300), nullable=True),
        sa.ForeignKeyConstraint(["title_id"], ["title.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("title_id"),
        sa.UniqueConstraint("video_id"),
    )
    op.create_index("ix_youtube_video_video_id", "youtube_video", ["video_id"], unique=False)

    op.create_table(
        "episode_theme",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("episode_id", sa.Integer(), nullable=False),
        sa.Column("theme_id", sa.Integer(), nullable=False),
        sa.Column("origin", sa.String(length=10), nullable=False),
        sa.Column("confirmed", sa.Boolean(), nullable=False),
        sa.ForeignKeyConstraint(["episode_id"], ["episode.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["theme_id"], ["theme.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("episode_id", "theme_id"),
    )
    op.create_index("ix_episode_theme_episode_id", "episode_theme", ["episode_id"], unique=False)
    op.create_index("ix_episode_theme_theme_id", "episode_theme", ["theme_id"], unique=False)

    # 原地加列，避免 SQLite 重建 title 表导致 title_fts 触发器丢失
    op.execute("ALTER TABLE title ADD COLUMN channel_id INTEGER REFERENCES channel(id)")
    op.create_index("ix_title_channel_id", "title", ["channel_id"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_title_channel_id", table_name="title")
    op.execute("ALTER TABLE title DROP COLUMN channel_id")

    op.drop_index("ix_episode_theme_theme_id", table_name="episode_theme")
    op.drop_index("ix_episode_theme_episode_id", table_name="episode_theme")
    op.drop_table("episode_theme")

    op.drop_index("ix_youtube_video_video_id", table_name="youtube_video")
    op.drop_table("youtube_video")

    op.drop_table("channel")
