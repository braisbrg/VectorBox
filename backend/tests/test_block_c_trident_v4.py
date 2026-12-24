"""Hermetic unit tests for Bloque C (Trident v4):
1) Adaptive + user-configurable min_vbs
2) Guarded rewatch booster & user_ratings.source provenance
3) Historical 'remember' vault section (naive UTC watched_date cutoff, >=3 anchors gate)
4) PATCH /me/preferences min_vbs validation + reset + cache invalidation
5) en.json / es.json key parity for remember section
"""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from pydantic import ValidationError
import pytest
from sqlalchemy.dialects import postgresql
from starlette.requests import Request

from models.schemas import TokenResponse, UserPreferencesRequest
from routers.movies import RateMovieRequest, web_rating_upsert
import routers.users as users_router
from services.clustering_service import _compute_kmeans_weights, _score_rated_rows, guarded_rewatch_bonus
from services.feed_service import DISPLAY_ORDER, SECTION_CACHE_TTLS
from services.import_reconcile import untouched_rows
from services.recommendation_engine import RecommendationEngine
from services.recommendation_service import (
    ADAPTIVE_MIN_VBS_FLOOR,
    RecommendationService,
    TRIDENT_MIN_QUALITY_SCORE,
    compute_adaptive_min_vbs,
)
from services.rss_service import rss_rating_upsert
from services.upload_pipeline import zip_rating_upsert


def _ur(*, rating=None, is_liked=False, watch_count=1, days_ago=None):
    wd = None if days_ago is None else (datetime.now(timezone.utc) - timedelta(days=days_ago)).replace(tzinfo=None)
    return SimpleNamespace(
        rating=rating,
        is_liked=is_liked,
        watch_count=watch_count,
        watched_date=wd,
    )


def _movie(tmdb_id, *, title=None, directors=None, collection_id=None, vbs=80.0):
    return SimpleNamespace(
        id=tmdb_id,
        tmdb_id=tmdb_id,
        title=title or f"Film {tmdb_id}",
        year=2000,
        runtime=110,
        directors=directors or [f"Director {tmdb_id}"],
        collection_id=collection_id,
        poster_path=f"/p/{tmdb_id}.jpg",
        backdrop_path=f"/b/{tmdb_id}.jpg",
        letterboxd_uri=f"https://letterboxd.com/film/{tmdb_id}/",
        vote_average=7.8,
        overview="Synopsis",
        vectorbox_score=vbs,
        imdb_rating=7.9,
        letterboxd_rating=4.0,
        metacritic_rating=75,
        title_es=None,
        overview_es=None,
        release_dates=None,
        genres=["Drama"],
    )


# --- 1. Adaptive + explicit min_vbs -------------------------------------------

def test_compute_adaptive_min_vbs_profiles_and_overrides():
    # High-VBS users stay at 62
    assert compute_adaptive_min_vbs([86.9, 87.8, 78.6, 88.2, 97.3]) == TRIDENT_MIN_QUALITY_SCORE
    # Fewer than 5 loved films default to 62 even with lower scores
    assert compute_adaptive_min_vbs([50.0, 52.0, 51.0, 49.0]) == TRIDENT_MIN_QUALITY_SCORE
    # Commercial / camp horror profiles adapt to median (rounded)
    assert compute_adaptive_min_vbs([46.7, 53.0, 58.8, 58.7, 52.0]) == 53
    assert compute_adaptive_min_vbs([53.9, 55.0, 47.4, 54.4, 58.0]) == 54
    # Ultra-low tastes clamp at ADAPTIVE_MIN_VBS_FLOOR (45)
    assert compute_adaptive_min_vbs([30.0, 35.0, 38.0, 40.0, 41.0]) == ADAPTIVE_MIN_VBS_FLOOR
    # Explicit user overrides bypass auto calculation & clamp 0..85
    assert compute_adaptive_min_vbs([90.0] * 10, user_min_vbs=0) == 0
    assert compute_adaptive_min_vbs([90.0] * 10, user_min_vbs=50) == 50
    assert compute_adaptive_min_vbs([40.0] * 10, user_min_vbs=85) == 85
    assert compute_adaptive_min_vbs([40.0] * 10, user_min_vbs=99) == 85


# --- 2. Guarded rewatch bonus & source provenance ----------------------------

def test_guarded_rewatch_bonus_blocks_unworthy_and_preserves_star_hierarchy():
    assert guarded_rewatch_bonus(3.5, False, 5) == 0.0
    assert guarded_rewatch_bonus(None, False, 10) == 0.0
    assert guarded_rewatch_bonus(4.5, False, 1) == 0.0
    assert guarded_rewatch_bonus(None, True, 2) > 0.0
    assert guarded_rewatch_bonus(4.0, False, 3) > 0.0

    # 4.0★ + 100 rewatches stays strictly below a single 5.0★ watch in _score_rated_rows
    rows = [
        (_ur(rating=5.0, is_liked=False, watch_count=1, days_ago=10), _movie(1)),
        (_ur(rating=4.0, is_liked=False, watch_count=100, days_ago=10), _movie(2)),
        (_ur(rating=3.0, is_liked=False, watch_count=10, days_ago=10), _movie(3)),
        (_ur(rating=None, is_liked=False, watch_count=5, days_ago=10), _movie(4)),
    ]
    scored, _ = _score_rated_rows(rows, half_life_days=730.0)
    by_id = {m.tmdb_id: s for s, _, m in scored}
    assert by_id[1] > by_id[2]
    assert by_id[4] == 0.0

    # KMeans weight: 3.0★ rewatch must not gain 1.5x boost; 4.5★ rewatch must
    w = _compute_kmeans_weights(
        [(_ur(rating=3.0, watch_count=4), 3.0), (_ur(rating=4.5, watch_count=3), 4.5)],
        use_recency_bias=False,
    )
    assert float(w[0]) == pytest.approx(0.35)
    assert float(w[1]) == pytest.approx(1.0)


@pytest.mark.asyncio
async def test_person_scores_and_signal_c_rewatch_guard_christmas_saga_scenario():
    rows = [
        (_ur(rating=3.0, is_liked=False, watch_count=5, days_ago=10), _movie(1, directors=["Chris Columbus"], collection_id=101)),
        (_ur(rating=4.5, is_liked=True, watch_count=3, days_ago=10), _movie(2, directors=["Saga Director"], collection_id=777)),
        (_ur(rating=4.5, is_liked=True, watch_count=3, days_ago=10), _movie(3, directors=["Saga Director"], collection_id=777)),
        (_ur(rating=4.5, is_liked=True, watch_count=3, days_ago=10), _movie(4, directors=["Saga Director"], collection_id=777)),
        (_ur(rating=5.0, is_liked=True, watch_count=1, days_ago=10), _movie(5, directors=["Standalone Auteur"], collection_id=None)),
        (_ur(rating=5.0, is_liked=True, watch_count=1, days_ago=10), _movie(6, directors=["Standalone Auteur"], collection_id=None)),
    ]

    class _FakeDB:
        async def execute(self, *_args, **_kwargs):
            return SimpleNamespace(all=lambda: rows)

    svc = RecommendationService(_FakeDB())
    scores = await svc._compute_person_scores(1, attr="directors", min_rating=3.0)
    assert scores["Standalone Auteur"] > scores["Saga Director"] > scores["Chris Columbus"]
    assert scores["Chris Columbus"] == pytest.approx(0.5, abs=0.05)

    # Signal C seed selection boosts 4.5★ rewatch over same-rating single watch, but leaves 3.5★ rewatch blocked
    c_seeds = RecommendationService._select_signal_c_seeds(
        [
            (_movie(11), _ur(rating=4.5, is_liked=False, watch_count=1, days_ago=10)),
            (_movie(12), _ur(rating=4.5, is_liked=False, watch_count=4, days_ago=10)),
        ],
        limit=2,
    )
    assert [m.tmdb_id for m in c_seeds] == [12, 11]


@pytest.mark.asyncio
async def test_source_provenance_compiled_queries_and_upserts():
    captured = []

    class _CaptureDB:
        async def execute(self, stmt):
            captured.append(stmt)
            return SimpleNamespace(all=lambda: [])

    await untouched_rows(_CaptureDB(), user_id=7, kept_movie_ids={10, 20})
    sql = str(captured[0].compile(dialect=postgresql.dialect()))
    assert "user_ratings.source" in sql
    assert "user_ratings.watch_count" in sql

    app_stmt = web_rating_upsert(7, 99, RateMovieRequest(rating=4.0))
    app_sql = str(app_stmt.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    assert "'app'" in app_sql

    zip_stmt = zip_rating_upsert(7, 99, {"rating": 4.0, "watch_count": 2})
    zip_sql = str(zip_stmt.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    assert "'letterboxd'" in zip_sql

    rss_stmt = rss_rating_upsert(7, 99, {"rating": 4.0}, rewatch_flag=True)
    rss_sql = str(rss_stmt.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    assert "'letterboxd'" in rss_sql


# --- 3. Historical "remember" vault section ----------------------------------

@pytest.mark.asyncio
async def test_remember_section_requires_three_historical_anchors_and_naive_cutoff():
    # Only 2 historical favorites (>365d): must return None (even if other rows were imported >365d ago without watched_date)
    few_rows = [
        (_ur(rating=5.0, days_ago=500), _movie(101)),
        (_ur(rating=None, is_liked=True, days_ago=400), _movie(102)),
    ]
    executed_queries = []

    class _EmptyDB:
        async def execute(self, query):
            executed_queries.append(query)
            return SimpleNamespace(all=lambda: few_rows)

    qdrant = SimpleNamespace(
        get_vectors_batch=AsyncMock(return_value={}),
        search_similar=AsyncMock(return_value=[]),
    )
    engine = RecommendationEngine(qdrant=qdrant)
    res_none = await engine.get_remember_section(1, _EmptyDB(), tmdb=None, qdrant=qdrant, seen_ids=set(), country="ES")
    assert res_none is None
    compiled = str(executed_queries[0].compile(dialect=postgresql.dialect()))
    where_sql = compiled.split("WHERE", 1)[1]
    assert "user_ratings.watched_date" in where_sql
    assert "created_at" not in where_sql

    # Verify parameter tzinfo bound to watched_date < cutoff is naive UTC
    compiled_params = executed_queries[0].compile(dialect=postgresql.dialect()).params
    cutoff_vals = [v for v in compiled_params.values() if isinstance(v, datetime)]
    assert cutoff_vals and all(dt.tzinfo is None for dt in cutoff_vals)

    # 3+ historical favorites -> builds "Like Your Old Favorites" deduping directors & collections
    anchors = [
        (_ur(rating=5.0, days_ago=600), _movie(101, directors=["Arch A"], collection_id=1)),
        (_ur(rating=5.0, days_ago=550), _movie(102, directors=["Arch B"], collection_id=2)),
        (_ur(rating=None, is_liked=True, days_ago=500), _movie(103, directors=["Arch C"], collection_id=3)),
    ]
    cands = [
        _movie(201, title="Dup Dir 1", directors=["Same Dir"], collection_id=None, vbs=82.0),
        _movie(202, title="Dup Dir 2", directors=["Same Dir"], collection_id=None, vbs=81.0),
        _movie(203, title="Dup Col 2", directors=["Other Dir"], collection_id=55, vbs=79.0),
        _movie(204, title="Dup Col 1", directors=["Third Dir"], collection_id=55, vbs=83.0),
    ]

    class _FullDB:
        def __init__(self):
            self.calls = 0

        async def execute(self, query):
            self.calls += 1
            if self.calls == 1:
                # Only what was asked for. 2026-12-23: the row read `title_es` without selecting it and vanished for everyone.
                asked = query.column_descriptions[1]["expr"].c.keys()
                return SimpleNamespace(all=lambda: [(ur, SimpleNamespace(**{c: getattr(m, c) for c in asked})) for ur, m in anchors])
            return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: cands))

    qdrant_full = SimpleNamespace(
        get_vectors_batch=AsyncMock(return_value={101: [1.0, 0.0], 102: [0.0, 1.0], 103: [0.5, 0.5]}),
        search_similar=AsyncMock(return_value=[
            {"movie_id": 201, "score": 0.91},
            {"movie_id": 202, "score": 0.89},
            {"movie_id": 204, "score": 0.87},
            {"movie_id": 203, "score": 0.85},
        ]),
    )
    provider_svc = SimpleNamespace(get_providers_batch=AsyncMock(return_value={}))
    seen = set()
    section = await engine.get_remember_section(
        1,
        _FullDB(),
        tmdb=None,
        qdrant=qdrant_full,
        seen_ids=seen,
        country="ES",
        provider_service=provider_svc,
        excluded_movie_ids={999},
        precomputed_anti_vector=[],
        min_vbs=54,
    )
    assert section is not None
    assert section.id == "remember"
    assert section.title == "Like Your Old Favorites"
    assert [it.id for it in section.items] == [201, 204]
    assert seen == {201, 204}
    assert "remember" in DISPLAY_ORDER
    assert SECTION_CACHE_TTLS["remember"] == 86400


# --- 4. PATCH /me/preferences min_vbs validation & reset ---------------------

@pytest.mark.asyncio
async def test_preferences_min_vbs_validation_set_and_reset(monkeypatch):
    with pytest.raises(ValidationError):
        UserPreferencesRequest(min_vbs=-1)
    with pytest.raises(ValidationError):
        UserPreferencesRequest(min_vbs=86)

    user = SimpleNamespace(
        id=42,
        username="tester",
        letterboxd_username=None,
        country="ES",
        streaming_providers=[8],
        language="en",
        onboarding_completed=True,
        include_shorts=False,
        min_vbs=None,
    )
    db = SimpleNamespace(commit=AsyncMock())
    monkeypatch.setattr(users_router, "get_user_or_404", AsyncMock(return_value=user))
    monkeypatch.setattr(users_router, "_serialize_user", AsyncMock(side_effect=lambda _d, u: {
        "id": u.id, "username": u.username, "include_shorts": u.include_shorts, "min_vbs": u.min_vbs,
        "country": u.country, "streaming_providers": u.streaming_providers, "language": u.language,
        "onboarding_completed": u.onboarding_completed, "letterboxd_username": u.letterboxd_username,
        "rated_count": 0, "cluster_count": 0,
    }))
    import services.cache_service as cache_service
    inv_mock = AsyncMock()
    monkeypatch.setattr(cache_service, "invalidate_user_cache", inv_mock)
    monkeypatch.setattr(users_router.limiter, "enabled", False)

    tok = TokenResponse(token="x", user_id=42, username="tester")
    req = Request({
        "type": "http",
        "method": "PATCH",
        "path": "/api/users/me/preferences",
        "headers": [],
        "client": ("127.0.0.1", 12345),
    })
    # Set explicit override to 50
    resp1 = await users_router.update_preferences(UserPreferencesRequest(min_vbs=50), req, tok, db)
    assert resp1["min_vbs"] == 50
    assert inv_mock.await_count == 1
    # Explicit null resets back to auto
    resp2 = await users_router.update_preferences(UserPreferencesRequest(min_vbs=None), req, tok, db)
    assert resp2["min_vbs"] is None
    assert inv_mock.await_count == 2


# --- 5. Frontend i18n parity -------------------------------------------------

def test_i18n_remember_keys_match_between_en_and_es():
    root = Path(__file__).resolve().parents[2]
    with (root / "frontend" / "messages" / "en.json").open(encoding="utf-8") as f:
        en = json.load(f)
    with (root / "frontend" / "messages" / "es.json").open(encoding="utf-8") as f:
        es = json.load(f)
    assert set(en["sections"].keys()) == set(es["sections"].keys())
    assert set(en["sec_info"].keys()) == set(es["sec_info"].keys())
    assert "remember" in en["sections"] and "remember" in en["sec_info"]
