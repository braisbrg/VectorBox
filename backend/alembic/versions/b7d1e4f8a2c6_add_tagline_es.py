"""Add movies.tagline_es: the tagline in Spanish, which TMDB already sends with the other translations.

Revision ID: b7d1e4f8a2c6
Revises: f0a1b2c3d4e5
Create Date: 2026-12-25
"""
from alembic import op
import sqlalchemy as sa

revision = "b7d1e4f8a2c6"
down_revision = "f0a1b2c3d4e5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("movies", sa.Column("tagline_es", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("movies", "tagline_es")
