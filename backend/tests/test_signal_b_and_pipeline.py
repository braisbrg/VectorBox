"""Hermetic tests for Signal B (Auteur) v4 scoring/vibe alignment and pipeline fixes."""
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import numpy as np
import pytest

from models.database import Movie
from services.movie_factory import MovieFactory
from services.omdb_client import OMDbClient
from services.recommendation_engine import _director_weight
from services.recommendation_service import (
    AUTEUR_RECENCY_FLOOR,
    RecommendationService,
)


class _FakeResult:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return list(self._rows)

    def scalars(self):
        return self


def test_director_weight_distinguishes_five_stars_from_four_point_five():
    assert _director_weight(5.0) == 2.5
    assert _director_weight(4.5) == 2.0
    assert _director_weight(5.0) > _director_weight(4.5) > _director_weight(4.0)


@pytest.mark.asyncio
async def test_compute_person_scores_attenuates_franchises_not_prolific_auteurs():
    """Prolific auteur with 5 distinct films outscores 3-film director whose entries share a saga."""
    now = datetime.now(timezone.utc)
    recent_watch = now - timedelta(days=30)

    # Scorsese-like: 5 standalone films (collection_id=None)
    prolific = [
        (
            SimpleNamespace(rating=4.5, is_liked=False, watched_date=recent_watch),
            SimpleNamespace(directors=["Prolific Auteur"], collection_id=None),
        )
        for _ in range(5)
    ]
    # Franchise-heavy: 3 films of 4.0★, 2 in same franchise + 1 standalone
    saga_dir = [
        (
            SimpleNamespace(rating=4.5, is_liked=False, watched_date=recent_watch),
            SimpleNamespace(directors=["Saga Director"], collection_id=101),
        ),
        (
            SimpleNamespace(rating=4.0, is_liked=False, watched_date=recent_watch),
            SimpleNamespace(directors=["Saga Director"], collection_id=101),
        ),
        (
            SimpleNamespace(rating=4.0, is_liked=False, watched_date=recent_watch),
            SimpleNamespace(directors=["Saga Director"], collection_id=None),
        ),
    ]

    db = MagicMock()
    db.execute = AsyncMock(return_value=_FakeResult(prolific + saga_dir))
    svc = RecommendationService(db=db, tmdb=MagicMock(), qdrant=None, redis_client=None)

    scores = await svc._compute_person_scores(1, attr="directors")
    assert scores["Prolific Auteur"] > scores["Saga Director"] * 2.0
    # Franchise diminishing return: 1st entry (1.0x) + 2nd entry (0.5x) + 3rd standalone
    assert scores["Saga Director"] < 4.3


@pytest.mark.asyncio
async def test_compute_person_scores_uses_recency_floor_and_like_boost():
    """Stale dated watches respect the 0.55 floor and unrated likes contribute like 4.5★."""
    now = datetime.now(timezone.utc)
    very_old = now - timedelta(days=5000)

    rows = [
        # Very old 4.5★ rated -> floored at AUTEUR_RECENCY_FLOOR (0.55)
        (
            SimpleNamespace(rating=4.5, is_liked=False, watched_date=very_old),
            SimpleNamespace(directors=["Floor Test"], collection_id=None),
        ),
        # Unrated like -> 4.5★ weight * neutral decay (0.55 here since median of [0.55] is 0.55)
        (
            SimpleNamespace(rating=None, is_liked=True, watched_date=None),
            SimpleNamespace(directors=["Unrated Like Test"], collection_id=None),
        ),
        # 4.5★ WITH heart -> gets AUTEUR_LIKE_BOOST (+0.25)
        (
            SimpleNamespace(rating=4.5, is_liked=True, watched_date=very_old),
            SimpleNamespace(directors=["Liked Boost Test"], collection_id=None),
        ),
    ]

    db = MagicMock()
    db.execute = AsyncMock(return_value=_FakeResult(rows))
    svc = RecommendationService(db=db, tmdb=MagicMock(), qdrant=None, redis_client=None)

    scores = await svc._compute_person_scores(1, attr="directors")
    assert scores["Floor Test"] == pytest.approx(2.0 * AUTEUR_RECENCY_FLOOR, rel=1e-4)
    assert scores["Unrated Like Test"] == pytest.approx(2.0 * AUTEUR_RECENCY_FLOOR, rel=1e-4)
    assert scores["Liked Boost Test"] > scores["Floor Test"]


@pytest.mark.asyncio
async def test_signal_b_vibe_alignment_filters_off_vibe_and_ranks_by_vbs_plus_vibe():
    """Candidates aligning with user's favorite vectors outrank off-vibe ones in Signal B."""
    dim = 8
    base_vec = np.array([1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0])
    near_vec = np.array([0.96, 0.28, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0])
    mid_vec = np.array([0.75, 0.66, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0])
    off_vec = np.array([0.10, 0.99, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0])  # cos ~ 0.10 < 0.65

    fav_rows = [
        (
            SimpleNamespace(rating=5.0, is_liked=True, watched_date=None),
            SimpleNamespace(tmdb_id=10 + i, directors=["Fav Dir"], collection_id=None),
        )
        for i in range(5)
    ]

    cand_off = Movie(id=201, tmdb_id=2001, title="Off Vibe High VBS", vectorbox_score=95.0, directors=["Fav Dir"], has_enriched_embedding=True)
    cand_mid = Movie(id=202, tmdb_id=2002, title="Mid Vibe Film", vectorbox_score=80.0, directors=["Fav Dir"], has_enriched_embedding=True)
    cand_near1 = Movie(id=203, tmdb_id=2003, title="Near Vibe Film 1", vectorbox_score=84.0, directors=["Fav Dir"], has_enriched_embedding=True)
    cand_near2 = Movie(id=204, tmdb_id=2004, title="Near Vibe Film 2", vectorbox_score=82.0, directors=["Fav Dir"], has_enriched_embedding=True)

    call_idx = {"n": 0}

    async def fake_execute(stmt, *args, **kwargs):
        call_idx["n"] += 1
        if call_idx["n"] == 1:
            return _FakeResult(fav_rows)
        if call_idx["n"] == 2:
            return _FakeResult([cand_off, cand_mid, cand_near1, cand_near2])
        if call_idx["n"] == 3:
            return _FakeResult([10 + i for i in range(5)])
        return _FakeResult([])

    vecs_map = {10 + i: base_vec.tolist() for i in range(5)}
    vecs_map.update({
        2001: off_vec.tolist(),
        2002: mid_vec.tolist(),
        2003: near_vec.tolist(),
        2004: near_vec.tolist(),
    })

    qdrant = MagicMock()
    qdrant.get_vectors_batch = AsyncMock(side_effect=lambda tids: {t: vecs_map[t] for t in tids if t in vecs_map})
    db = MagicMock()
    db.execute = AsyncMock(side_effect=fake_execute)

    svc = RecommendationService(db=db, tmdb=MagicMock(), qdrant=qdrant, redis_client=None)
    res = await svc._compute_auteur_signal_raw(user_id=1, exclude_ids=set(), excluded_movie_ids=set(), precomputed_anti_vector=None)

    titles = [m.title for m in res]
    assert "Off Vibe High VBS" not in titles
    assert titles[0] == "Near Vibe Film 1"
    assert titles[-1] == "Mid Vibe Film"


@pytest.mark.asyncio
async def test_movie_factory_populates_derived_release_dates():
    tmdb = MagicMock()
    tmdb.get_movie_details = AsyncMock(
        return_value={
            "id": 999999,
            "title": "Test Release Dates Film",
            "original_title": "Test Release Dates Film",
            "release_date": "2025-10-10",
            "runtime": 110,
            "genres": [{"id": 18, "name": "Drama"}],
            "overview": "A quiet drama about a projectionist restoring forgotten archival prints across winter towns.",
            "vote_average": 7.4,
            "vote_count": 300,
            "popularity": 12.0,
            "original_language": "en",
            "imdb_id": "tt9999999",
            "directors": ["A. Director"],
            "cast": ["Actor One"],
            "keywords_flat": ["cinema"],
            "release_dates": {
                "results": [
                    {"iso_3166_1": "FR", "release_dates": [{"type": 3, "release_date": "2025-09-01T00:00:00.000Z"}]},
                    {"iso_3166_1": "ES", "release_dates": [{"type": 3, "release_date": "2025-11-15T00:00:00.000Z"}]},
                    {"iso_3166_1": "US", "release_dates": [{"type": 3, "release_date": "2025-10-10T00:00:00.000Z"}]},
                ]
            },
        }
    )
    omdb = OMDbClient.__new__(OMDbClient)
    omdb.fetch_movie_data = AsyncMock(return_value=None)
    emb = MagicMock()
    emb.generate_embedding = MagicMock(return_value=np.zeros(768, dtype=np.float32))

    factory = MovieFactory(tmdb, omdb, emb, groq_client=None)
    movie, _, _ = await factory.build_movie(999999)

    assert movie is not None
    assert movie.release_date_es == date(2025, 11, 15)
    assert movie.release_date_us == date(2025, 10, 10)
    assert movie.release_date_ww == date(2025, 9, 1)


@pytest.mark.asyncio
async def test_maintenance_orchestrator_includes_mdblist_sync_phase(monkeypatch):
    from scripts.maintenance_orchestrator import DEFAULT_PHASES, PHASE_FNS, phase_mdblist_sync

    assert 14 in PHASE_FNS
    assert PHASE_FNS[14][0] == "mdblist_sync"
    phases = [int(p) for p in DEFAULT_PHASES.split(",")]
    assert 14 in phases
    assert phases.index(14) < phases.index(6)
    assert phases.index(14) < phases.index(12)

    monkeypatch.delenv("MDBLIST_API_KEY", raising=False)
    res = await phase_mdblist_sync(limit=100, dry_run=True)
    assert res == {"skipped": "missing_api_key"}
