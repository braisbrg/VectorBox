"""Add Letterboxd rating/votes and mdblist_synced_at columns to movies.

Revision ID: a5b6c7d8e9f0
Revises: z4a5b6c7d8e9
Create Date: 2026-12-13
"""
from alembic import op

revision = "a5b6c7d8e9f0"
down_revision = "z4a5b6c7d8e9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE movies ADD COLUMN IF NOT EXISTS letterboxd_rating DOUBLE PRECISION")
    op.execute("ALTER TABLE movies ADD COLUMN IF NOT EXISTS letterboxd_vote_count INTEGER")
    op.execute("ALTER TABLE movies ADD COLUMN IF NOT EXISTS mdblist_synced_at TIMESTAMPTZ")
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_movies_mdblist_unsynced "
        "ON movies (vote_count DESC NULLS LAST) WHERE mdblist_synced_at IS NULL"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_movies_mdblist_unsynced")
    op.execute("ALTER TABLE movies DROP COLUMN IF EXISTS mdblist_synced_at")
    op.execute("ALTER TABLE movies DROP COLUMN IF EXISTS letterboxd_vote_count")
    op.execute("ALTER TABLE movies DROP COLUMN IF EXISTS letterboxd_rating")
