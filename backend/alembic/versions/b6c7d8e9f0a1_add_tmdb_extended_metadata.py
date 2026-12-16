"""Add free TMDB extended metadata columns (studios, crew, budget/revenue, videos).

Revision ID: b6c7d8e9f0a1
Revises: a5b6c7d8e9f0
Create Date: 2026-12-16
"""
from alembic import op

revision = "b6c7d8e9f0a1"
down_revision = "a5b6c7d8e9f0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE movies ADD COLUMN IF NOT EXISTS production_companies VARCHAR[]")
    op.execute("ALTER TABLE movies ADD COLUMN IF NOT EXISTS writers VARCHAR[]")
    op.execute("ALTER TABLE movies ADD COLUMN IF NOT EXISTS composers VARCHAR[]")
    op.execute("ALTER TABLE movies ADD COLUMN IF NOT EXISTS cinematographers VARCHAR[]")
    op.execute("ALTER TABLE movies ADD COLUMN IF NOT EXISTS budget BIGINT")
    op.execute("ALTER TABLE movies ADD COLUMN IF NOT EXISTS revenue BIGINT")
    op.execute("ALTER TABLE movies ADD COLUMN IF NOT EXISTS videos JSONB")
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_movies_production_companies_gin "
        "ON movies USING GIN (production_companies)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_movies_tmdb_ext_missing "
        "ON movies (vote_count DESC NULLS LAST) WHERE production_companies IS NULL"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_movies_tmdb_ext_missing")
    op.execute("DROP INDEX IF EXISTS ix_movies_production_companies_gin")
    op.execute("ALTER TABLE movies DROP COLUMN IF EXISTS videos")
    op.execute("ALTER TABLE movies DROP COLUMN IF EXISTS revenue")
    op.execute("ALTER TABLE movies DROP COLUMN IF EXISTS budget")
    op.execute("ALTER TABLE movies DROP COLUMN IF EXISTS cinematographers")
    op.execute("ALTER TABLE movies DROP COLUMN IF EXISTS composers")
    op.execute("ALTER TABLE movies DROP COLUMN IF EXISTS writers")
    op.execute("ALTER TABLE movies DROP COLUMN IF EXISTS production_companies")
