"""Add users.min_vbs and user_ratings.source columns for Trident v4.

Revision ID: c7d8e9f0a1b2
Revises: b6c7d8e9f0a1
Create Date: 2026-12-16
"""
from alembic import op

revision = "c7d8e9f0a1b2"
down_revision = "b6c7d8e9f0a1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS min_vbs INTEGER")
    op.execute(
        "ALTER TABLE user_ratings "
        "ADD COLUMN IF NOT EXISTS source VARCHAR(20) NOT NULL DEFAULT 'letterboxd'"
    )
    op.execute("UPDATE user_ratings SET source = 'app' WHERE watch_count = 0")


def downgrade() -> None:
    op.execute("ALTER TABLE user_ratings DROP COLUMN IF EXISTS source")
    op.execute("ALTER TABLE users DROP COLUMN IF EXISTS min_vbs")
