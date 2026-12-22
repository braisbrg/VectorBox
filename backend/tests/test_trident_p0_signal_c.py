"""Hermetic regression tests for Trident Signal C L2 seed selection (likes + recency)."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from models.database import Movie
from services.recommendation_service import RecommendationService


class _TupleOrScalarResult:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return list(self._rows)

    def scalars(self):
        return self


def test_select_signal_c_seeds_blends_unrated_recent_likes_with_five_star_classics():
    """Sabela-like profile: recent unrated likes (4.5 theoretical) outrank stale 4.5★ without heart,
    while timeless 5★+❤️ favorites remain in the top-8 seed window."""
    now = datetime(2026, 12, 14, tzinfo=timezone.utc)
    rows = [
        (
            SimpleNamespace(id=1, tmdb_id=1, title="5★ Undated Liked Classic"),
            SimpleNamespace(rating=5.0, is_liked=True, watched_date=None),
        ),
        (
            SimpleNamespace(id=2, tmdb_id=2, title="4.5★ Stale 2022 Liked"),
            SimpleNamespace(rating=4.5, is_liked=True, watched_date=now - timedelta(days=1500)),
        ),
        (
            SimpleNamespace(id=3, tmdb_id=3, title="Recent 2025 Unrated Like"),
            SimpleNamespace(rating=None, is_liked=True, watched_date=now - timedelta(days=300)),
        ),
        (
            SimpleNamespace(id=4, tmdb_id=4, title="Very Stale 2018 Unrated Like"),
            SimpleNamespace(rating=None, is_liked=True, watched_date=now - timedelta(days=2800)),
        ),
    ]

    picked = RecommendationService._select_signal_c_seeds(rows, now=now, limit=3)
    titles = [m.title for m in picked]
    assert titles[0] == "Recent 2025 Unrated Like"
    assert "5★ Undated Liked Classic" in titles
    assert "Very Stale 2018 Unrated Like" not in titles


def test_select_signal_c_seeds_keeps_recent_five_stars_over_old_unrated_likes():
    """bbgkepler-like profile: recent 5★+❤️ beats unrated likes even with theoretical 4.5."""
    now = datetime(2026, 12, 14, tzinfo=timezone.utc)
    rows = [
        (
            SimpleNamespace(id=1, tmdb_id=1, title="Old Unrated Like"),
            SimpleNamespace(rating=None, is_liked=True, watched_date=now - timedelta(days=1200)),
        ),
        (
            SimpleNamespace(id=2, tmdb_id=2, title="Recent 5★ Liked"),
            SimpleNamespace(rating=5.0, is_liked=True, watched_date=now - timedelta(days=60)),
        ),
        (
            SimpleNamespace(id=3, tmdb_id=3, title="Recent 5★ Unliked"),
            SimpleNamespace(rating=5.0, is_liked=False, watched_date=now - timedelta(days=60)),
        ),
    ]

    picked = RecommendationService._select_signal_c_seeds(rows, now=now, limit=2)
    assert [m.title for m in picked] == ["Recent 5★ Liked", "Recent 5★ Unliked"]


def test_select_signal_c_seeds_supports_like_only_user():
    """User with zero numeric stars still gets their most recent liked films as Signal C seeds."""
    now = datetime(2026, 12, 14, tzinfo=timezone.utc)
    rows = [
        (
            SimpleNamespace(id=1, tmdb_id=1, title="Older Like"),
            SimpleNamespace(rating=None, is_liked=True, watched_date=now - timedelta(days=500)),
        ),
        (
            SimpleNamespace(id=2, tmdb_id=2, title="Newest Like"),
            SimpleNamespace(rating=None, is_liked=True, watched_date=now - timedelta(days=10)),
        ),
    ]

    picked = RecommendationService._select_signal_c_seeds(rows, now=now, limit=2)
    assert [m.title for m in picked] == ["Newest Like", "Older Like"]


@pytest.mark.asyncio
async def test_signal_c_filters_genre_score_and_exclusions():
    """Signal C keeps enriched genre-overlapping films >= MIN_SIGNAL_C_SCORE and skips excluded IDs."""
    seed = SimpleNamespace(id=1, tmdb_id=101, genres=["Drama", "Romance"])
    seed_ur = SimpleNamespace(rating=5.0, is_liked=True, watched_date=datetime(2026, 10, 1, tzinfo=timezone.utc))
    cand_keep = Movie(
        id=10,
        tmdb_id=201,
        title="Keep Film",
        genres=["Drama"],
        has_enriched_embedding=True,
        vectorbox_score=74.0,
    )
    cand_low_vbs = Movie(
        id=11,
        tmdb_id=202,
        title="Low Score Film",
        genres=["Drama"],
        has_enriched_embedding=True,
        vectorbox_score=58.0,
    )
    cand_wrong_genre = Movie(
        id=12,
        tmdb_id=203,
        title="Wrong Genre Film",
        genres=["Horror"],
        has_enriched_embedding=True,
        vectorbox_score=85.0,
    )
    cand_excluded_internal = Movie(
        id=13,
        tmdb_id=204,
        title="Excluded Internal Film",
        genres=["Romance"],
        has_enriched_embedding=True,
        vectorbox_score=82.0,
    )

    call_idx = {"n": 0}

    async def fake_execute(stmt, *args, **kwargs):
        call_idx["n"] += 1
        if call_idx["n"] == 1:
            return _TupleOrScalarResult([(seed_ur, seed)])
        return _TupleOrScalarResult([cand_keep, cand_low_vbs, cand_wrong_genre, cand_excluded_internal])

    db = MagicMock()
    db.execute = AsyncMock(side_effect=fake_execute)
    tmdb = MagicMock()
    tmdb.get_movie_recommendations = AsyncMock(
        return_value=[{"id": 201}, {"id": 202}, {"id": 203}, {"id": 204}, {"id": 205}]
    )

    svc = RecommendationService(db=db, tmdb=tmdb, qdrant=MagicMock(), redis_client=None)
    result = await svc._compute_crowd_signal_raw(
        user_id=210,
        exclude_ids={205},
        excluded_movie_ids={13},
    )

    assert [m.tmdb_id for m in result] == [201]
