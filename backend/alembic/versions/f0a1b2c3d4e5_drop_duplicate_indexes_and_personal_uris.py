"""Drop indexes that duplicate another one, and rewrite Letterboxd URIs that name a member.

Every `ix_*_id` repeats its table's primary key (41 MB on movie_availability alone), and three
more repeat a unique index. They are never needed and every write pays for them.

77 `movies.letterboxd_uri` held a member's own page (`/<member>/film/<slug>/1/`), copied from
their RSS feed and served to everybody. 887 more were `boxd.it` short links, which can point to
a diary entry; both become the public film page.

Revision ID: f0a1b2c3d4e5
Revises: e9f0a1b2c3d4
Create Date: 2026-12-22
"""
from alembic import op

revision = "f0a1b2c3d4e5"
down_revision = "e9f0a1b2c3d4"
branch_labels = None
depends_on = None

_DUPLICATES = {
    "ix_users_id": "users (id)",
    "ix_movies_id": "movies (id)",
    "ix_user_ratings_id": "user_ratings (id)",
    "ix_user_clusters_id": "user_clusters (id)",
    "ix_streaming_providers_id": "streaming_providers (id)",
    "ix_movie_availability_id": "movie_availability (id)",
    "idx_movie_tmdb": "movies (tmdb_id)",
    "idx_movies_collection_id": "movies (collection_id) WHERE collection_id IS NOT NULL",
}


def upgrade() -> None:
    for name in _DUPLICATES:
        op.execute(f"DROP INDEX IF EXISTS {name}")
    # The uq_user_ratings_user_movie constraint already enforces the same pair.
    op.execute("DROP INDEX IF EXISTS idx_user_movie")
    op.execute(
        r"""
        UPDATE movies
        SET letterboxd_uri = 'https://letterboxd.com/film/' || substring(letterboxd_uri from '/film/([A-Za-z0-9_-]+)') || '/'
        WHERE letterboxd_uri ~ 'letterboxd\.com/[^/]+/film/[A-Za-z0-9_-]+'
        """
    )
    op.execute(
        "UPDATE movies SET letterboxd_uri = 'https://letterboxd.com/tmdb/' || tmdb_id WHERE letterboxd_uri LIKE '%boxd.it/%'"
    )


def downgrade() -> None:
    """Restore the indexes; the rewritten URIs stay, since the old ones named a member."""
    for name, target in _DUPLICATES.items():
        op.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {target}")
    op.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_user_movie ON user_ratings (user_id, movie_id)")
