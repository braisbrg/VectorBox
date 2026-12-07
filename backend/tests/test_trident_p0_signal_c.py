"""Hermetic regression tests for Trident Signal C P0 seed ordering."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy.dialects import postgresql

from models.database import Movie
from services.recommendation_service import RecommendationService


class _ScalarListResult:
    def __init__(self, rows):
        self._rows = rows

    def scalars(self):
        return self

    def all(self):
        return list(self._rows)


@pytest.mark.asyncio
async def test_signal_c_seed_query_orders_rating_nulls_last():
    """Verify compiled PostgreSQL ORDER BY puts NULL ratings last and likes first on ties."""
    executed_stmts = []

    async def fake_execute(stmt, *args, **kwargs):
        executed_stmts.append(stmt)
        return _ScalarListResult([])

    db = MagicMock()
    db.execute = AsyncMock(side_effect=fake_execute)
    tmdb = MagicMock()
    tmdb.get_movie_recommendations = AsyncMock(return_value=[])

    svc = RecommendationService(db=db, tmdb=tmdb, qdrant=MagicMock(), redis_client=None)
    result = await svc._compute_crowd_signal_raw(user_id=1844, exclude_ids=set(), excluded_movie_ids=set())

    assert result == []
    assert len(executed_stmts) == 1
    compiled = str(executed_stmts[0].compile(dialect=postgresql.dialect()))
    assert (
        "ORDER BY user_ratings.rating DESC NULLS LAST, "
        "user_ratings.is_liked DESC NULLS LAST, "
        "user_ratings.watched_date DESC NULLS LAST"
    ) in compiled


@pytest.mark.asyncio
async def test_signal_c_filters_genre_score_and_exclusions():
    """Signal C keeps enriched genre-overlapping films >= MIN_SIGNAL_C_SCORE and skips excluded IDs."""
    seed = SimpleNamespace(id=1, tmdb_id=101, genres=["Drama", "Romance"])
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
            return _ScalarListResult([seed])
        return _ScalarListResult([cand_keep, cand_low_vbs, cand_wrong_genre, cand_excluded_internal])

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
