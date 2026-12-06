"""Add GIN, pg_trgm, partial is_upcoming, and movie_availability performance indexes.

Revision ID: z4a5b6c7d8e9
Revises: y3z4a5b6c7d8
Create Date: 2026-12-06
"""
from alembic import op

revision = "z4a5b6c7d8e9"
down_revision = "y3z4a5b6c7d8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE INDEX IF NOT EXISTS ix_movies_directors_gin ON movies USING gin (directors)")
    op.execute('CREATE INDEX IF NOT EXISTS ix_movies_cast_gin ON movies USING gin ("cast")')
    op.execute("CREATE INDEX IF NOT EXISTS ix_movies_keywords_gin ON movies USING gin (keywords)")

    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_movies_title_trgm ON movies USING gin (lower(title) gin_trgm_ops)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_movies_title_es_trgm ON movies "
        "USING gin (lower(COALESCE(title_es, '')) gin_trgm_ops)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_movies_original_title_trgm ON movies "
        "USING gin (lower(COALESCE(original_title, '')) gin_trgm_ops)"
    )

    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_movies_upcoming_true ON movies (year) WHERE is_upcoming IS TRUE"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_movie_availability_country ON movie_availability (country_code)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_movie_availability_providers_gin ON movie_availability USING gin (providers)"
    )

    op.execute("DROP INDEX IF EXISTS idx_movie_vectorbox_score")
    op.execute("DROP INDEX IF EXISTS idx_movie_year_genre")


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_movie_availability_providers_gin")
    op.execute("DROP INDEX IF EXISTS ix_movie_availability_country")
    op.execute("DROP INDEX IF EXISTS ix_movies_upcoming_true")
    op.execute("DROP INDEX IF EXISTS ix_movies_original_title_trgm")
    op.execute("DROP INDEX IF EXISTS ix_movies_title_es_trgm")
    op.execute("DROP INDEX IF EXISTS ix_movies_title_trgm")
    op.execute("DROP INDEX IF EXISTS ix_movies_keywords_gin")
    op.execute("DROP INDEX IF EXISTS ix_movies_cast_gin")
    op.execute("DROP INDEX IF EXISTS ix_movies_directors_gin")
