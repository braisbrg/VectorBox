"""Hermetic tests for the Dec 2026 full product-audit fixes (Blocks 1-4)."""
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np
import pytest
from fastapi import HTTPException

from models.schemas import FeedItem, FeedSection
from routers.directors import library_shape
from routers.onboarding import TAG_FILTERS
from routers.recommendations import _parse_provider_ids
from routers.similar import blend_queries
from routers.users import stats_buckets
from scheduler import _showcase_host_header
from services.feed_service import DEDUP_ORDER, DISPLAY_ORDER, FeedService, get_cached_rank
from services.group_fusion import LIST_WEIGHTS, fuse, member_lists


def test_dedup_order_puts_picked_for_you_before_popular_and_drops_random_picks():
    assert "random_picks" not in DISPLAY_ORDER
    assert "random_picks" not in DEDUP_ORDER
    assert DEDUP_ORDER.index("picked_for_you") < DEDUP_ORDER.index("popular_letterboxd")
    assert set(DEDUP_ORDER) == set(DISPLAY_ORDER)


@pytest.mark.asyncio
async def test_get_cached_rank_ignores_filtered_keys():
    flt_key = b"section:v5:1:picked_for_you:ES:|flt:abc1234567"
    main_key = b"section:v5:1:picked_for_you:ES:"
    flt_section = FeedSection(id="picked_for_you", title="Filtered", items=[FeedItem(id=999, title="Wrong")])
    main_section = FeedSection(
        id="picked_for_you",
        title="Main",
        items=[FeedItem(id=111, title="First"), FeedItem(id=999, title="Second")],
    )

    class _FakeRedis:
        async def scan_iter(self, **_kwargs):
            for k in (flt_key, main_key):
                yield k

        async def get(self, key):
            return flt_section.model_dump_json() if key == flt_key else main_section.model_dump_json()

    with patch("services.feed_service.get_shared_redis", return_value=_FakeRedis()):
        rank = await get_cached_rank(1, 999)
    assert rank == (2, 2)


def test_group_fusion_drops_dead_cent_and_supports_member_weights():
    assert "cent" not in LIST_WEIGHTS
    a = member_lists(neighbours={1: [10]}, loved=[1])
    b = member_lists(neighbours={2: [20]}, loved=[2])
    quality = {10: 80.0, 20: 80.0}
    runtime = {10: 100.0, 20: 100.0}
    dirs = {10: ["Dir A"], 20: ["Dir B"]}

    ranked_b = fuse([a, b], quality, runtime, dirs, member_weights=[1.0, 2.0])
    assert ranked_b[0] == 20
    ranked_a = fuse([a, b], quality, runtime, dirs, member_weights=[2.0, 1.0])
    assert ranked_a[0] == 10


def test_blend_queries_guards_zero_norm_vectors():
    assert blend_queries([np.zeros(4)]) == []
    out = blend_queries([np.zeros(4), np.array([3.0, 4.0, 0.0, 0.0])])
    assert len(out) == 1
    assert np.allclose(out[0], [0.6, 0.8, 0.0, 0.0])


def test_parse_provider_ids_rejects_non_numeric():
    assert _parse_provider_ids("8, 337") == [8, 337]
    assert _parse_provider_ids("") == []
    with pytest.raises(HTTPException) as exc:
        _parse_provider_ids("8,netflix")
    assert exc.value.status_code == 400


def test_tag_filters_contain_no_empty_noop_entries():
    assert all(bool(cfg) for cfg in TAG_FILTERS.values())
    assert "Drama" not in (TAG_FILTERS["Temáticas oscuras"].get("include_genres") or [])


def test_showcase_host_header_respects_trusted_hosts(monkeypatch):
    monkeypatch.setenv("TRUSTED_HOSTS", "api.vectorbox.app,other.example")
    assert _showcase_host_header() == {"Host": "api.vectorbox.app"}
    monkeypatch.setenv("TRUSTED_HOSTS", "localhost,api.vectorbox.app")
    assert _showcase_host_header() == {}


def test_director_library_shape_handles_stale_upcoming_and_film_states():
    old_release = date.today() - timedelta(days=90)
    rows = [
        (1, "Released Old Flag", 2025, "/p.jpg", 92.0, None, False, True, True, old_release, None, None, 1000, 120, False),
        (2, "Short Film", 2024, "/s.jpg", 99.0, None, False, False, False, None, None, None, 1000, 12, False),
        (3, "Seen Film", 2020, "/x.jpg", 85.0, 4.5, True, False, False, None, None, None, 2000, 110, True),
    ]
    out = library_shape(rows, 3.8)
    assert out["best_unseen"]["tmdb_id"] == 1
    assert out["film_states"]["1"]["is_watchlist"] is True
    assert out["film_states"]["3"]["is_liked"] is True


def test_stats_buckets_supports_optional_likes_and_letterboxd_delta():
    row = (
        4.5, None, 1, 2020, 100, ["Drama"], "en", ["Dir"], "Film", 1,
        8.0, 10_000, ["USA"], ["Actor"], 70.0, 75.0, True, 4.0,
    )
    out = stats_buckets([row])
    assert out["liked_films"] == 1
    assert out["vs_crowd_letterboxd"] == {"delta": 0.5, "films": 1}


@pytest.mark.asyncio
async def test_group_vibe_empty_returns_object_shape():
    from routers.rss import GroupVibeRequest, get_group_recommendations

    handler = get_group_recommendations.__wrapped__ if hasattr(get_group_recommendations, "__wrapped__") else get_group_recommendations
    db = MagicMock()
    db.execute = AsyncMock(
        return_value=SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: []))
    )
    fake_rss = MagicMock()
    fake_rss.get_group_recommendations_hybrid = AsyncMock(return_value=[])
    fake_rss.aclose = AsyncMock()
    payload = GroupVibeRequest(usernames=["alice", "bob"], country_code="US")

    with patch("routers.rss.RSSService", return_value=fake_rss):
        out = await handler(
            request=None,
            payload=payload,
            db=db,
            tmdb=MagicMock(),
            qdrant=MagicMock(),
            current_user=SimpleNamespace(user_id=1),
        )
    assert isinstance(out, dict)
    assert out["recommendations"] == []
    assert [m["username"] for m in out["members"]] == ["alice", "bob"]


@pytest.mark.asyncio
async def test_feed_service_force_refresh_skips_redis_mget():
    fake_redis = AsyncMock()
    fake_redis.mget = AsyncMock(return_value=[])
    svc = FeedService(qdrant=MagicMock(), embedding_service=MagicMock())
    svc.engine._get_anti_vector = AsyncMock(return_value=None)
    svc.engine.get_upcoming_section = AsyncMock(return_value=None)
    svc.engine.get_leaving_soon_section = AsyncMock(return_value=None)

    cm = MagicMock()
    fake_sess = AsyncMock()
    fake_sess.scalar = AsyncMock(return_value=False)
    fake_sess.execute = AsyncMock(return_value=SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: [])))
    cm.__aenter__ = AsyncMock(return_value=fake_sess)
    cm.__aexit__ = AsyncMock(return_value=False)

    with patch("services.feed_service.AsyncSessionLocal", return_value=cm), \
         patch("services.feed_service.get_excluded_id_sets", AsyncMock(return_value=(set(), set()))):
        await svc.get_main_feed(
            1, "ES", [], MagicMock(), MagicMock(), redis_client=fake_redis, force_refresh=True
        )
    fake_redis.mget.assert_not_called()


def test_user_schemas_import_and_reject_bool_providers():
    from datetime import datetime, timezone
    from pydantic import ValidationError
    from models.schemas import UserPreferencesRequest, UserResponse

    u = UserResponse(id=1, username="alice", country_code="ES", created_at=datetime.now(timezone.utc))
    assert u.streaming_providers == []
    with pytest.raises(ValidationError):
        UserPreferencesRequest(streaming_providers=[True])


@pytest.mark.asyncio
async def test_read_cached_trident_signals_handles_list_of_dicts():
    import json
    from services.explain_service import _read_cached_trident_signals

    class _FakeRedis:
        async def scan_iter(self, match, **_kwargs):
            if ":crowd:" in match:
                yield b"signal_cache:1:crowd:abc"

        async def get(self, _key):
            return json.dumps([{"movie_id": 42, "score": 1.0}])

    with patch("services.explain_service.get_shared_redis", return_value=_FakeRedis()):
        res = await _read_cached_trident_signals(1, 42)
    assert res == {"vibe": False, "auteur": False, "crowd": True}


def test_group_vibe_request_dedupes_handles_and_validates_country():
    from pydantic import ValidationError
    from routers.rss import GroupVibeRequest

    req = GroupVibeRequest(usernames=["alice", "bob", "ALICE"], country_code="es")
    assert req.usernames == ["alice", "bob"]
    with pytest.raises(ValidationError):
        GroupVibeRequest(usernames=["alice", "ALICE"])
    with pytest.raises(ValidationError):
        GroupVibeRequest(usernames=["alice", "bob"], country_code="1A")


def test_parse_provider_ids_rejects_unicode_digits():
    with pytest.raises(HTTPException) as exc:
        _parse_provider_ids("8,²")
    assert exc.value.status_code == 400


def test_showcase_host_header_skips_wildcards(monkeypatch):
    monkeypatch.setenv("TRUSTED_HOSTS", "*.example.com")
    assert _showcase_host_header() == {}
    monkeypatch.setenv("TRUSTED_HOSTS", "*.example.com,api.example.com")
    assert _showcase_host_header() == {"Host": "api.example.com"}


@pytest.mark.asyncio
async def test_get_cached_rank_scans_past_first_unmatched_section():
    k1 = b"section:v5:1:picked_for_you:US:"
    k2 = b"section:v5:1:picked_for_you:ES:"
    s1 = FeedSection(id="picked_for_you", title="US", items=[FeedItem(id=100, title="Other")])
    s2 = FeedSection(id="picked_for_you", title="ES", items=[FeedItem(id=200, title="Target")])

    class _FakeRedis:
        async def scan_iter(self, **_kwargs):
            for k in (k1, k2):
                yield k

        async def get(self, key):
            return s1.model_dump_json() if key == k1 else s2.model_dump_json()

    with patch("services.feed_service.get_shared_redis", return_value=_FakeRedis()):
        assert await get_cached_rank(1, 200) == (1, 1)


def test_director_library_shape_excludes_rejected_from_best_unseen():
    rows = [
        (1, "Rejected Great", 2020, "/r.jpg", 95.0, None, False, False, False, None, None, None, 1000, 120, False, True),
        (2, "Good Unseen", 2021, "/g.jpg", 80.0, None, False, False, False, None, None, None, 1000, 110, False, False),
    ]
    out = library_shape(rows, 3.8)
    assert out["best_unseen"]["tmdb_id"] == 2


@pytest.mark.asyncio
async def test_similar_movies_tmdb_fallback_handles_list_and_skips_upcoming_db_rows(monkeypatch):
    from starlette.requests import Request
    from routers.similar import get_similar_movies, limiter

    monkeypatch.setattr(limiter, "enabled", False)

    source_movie = SimpleNamespace(
        id=400, tmdb_id=550, title="Fight Club", overview="Insomniac", genres=["Drama"], cinematic_description=None
    )
    upcoming_local = SimpleNamespace(
        id=402,
        tmdb_id=8888,
        title="Unreleased",
        is_excluded=False,
        is_adult=False,
        is_upcoming=True,
        year=2027,
        vectorbox_score=80,
        vote_count=100,
        poster_path="/u.jpg",
    )
    good_local = SimpleNamespace(
        id=403,
        tmdb_id=7777,
        title="Good Local",
        runtime=101,
        overview="Ok",
        poster_path="/g.jpg",
        year=2022,
        vote_average=7.8,
        vectorbox_score=76,
        imdb_rating=7.7,
        metacritic_rating=72,
        title_es=None,
        overview_es=None,
        is_excluded=False,
        is_adult=False,
        is_upcoming=False,
        vote_count=500,
    )

    src_res = MagicMock()
    src_res.scalar_one_or_none.return_value = source_movie
    fallback_res = MagicMock()
    fallback_res.scalars.return_value.all.return_value = [upcoming_local, good_local]
    id_res = MagicMock()
    id_res.all.return_value = [SimpleNamespace(id=403, tmdb_id=7777)]

    db = AsyncMock()
    db.execute = AsyncMock(side_effect=[src_res, fallback_res, id_res])

    qdrant = AsyncMock()
    qdrant.get_vector = AsyncMock(return_value=[0.1] * 8)
    qdrant.search_similar = AsyncMock(return_value=[])

    tmdb = AsyncMock()
    tmdb.get_movie_recommendations = AsyncMock(
        return_value=[
            {"id": 8888, "title": "Unreleased", "vote_count": 100, "release_date": "2027-01-01"},
            {"id": 7777, "title": "Good Local", "vote_count": 500, "release_date": "2022-01-01"},
        ]
    )

    class _FakeProviders:
        def __init__(self, _db, _tmdb):
            pass

        async def get_providers_batch(self, _ids, _country="ES"):
            return {}

    bg = MagicMock()
    req = Request({"type": "http", "method": "GET", "path": "/api/recommendations/similar/550", "headers": []})
    with patch("routers.similar._fetch_gated_similar_movies", AsyncMock(return_value={})), \
         patch("routers.similar.ProviderService", _FakeProviders):
        out = await get_similar_movies(
            request=req,
            tmdb_id=550,
            background_tasks=bg,
            limit=12,
            country_code="ES",
            current_user=None,
            db=db,
            tmdb=tmdb,
            qdrant=qdrant,
            embedding_service=MagicMock(),
        )
    assert [r["movie_id"] for r in out["recommendations"]] == [7777]
    bg.add_task.assert_not_called()


@pytest.mark.asyncio
async def test_a_watchlist_film_about_to_leave_opens_the_watchlist_row(monkeypatch):
    """2026-12-24: "Leaving", low on the page, won the film over the watchlist row, the second one: 5 films of one
    account's list would have left their services far from where they are looked for."""
    from services import feed_service

    def row(sid, *items):
        return AsyncMock(return_value=FeedSection(id=sid, title=sid, items=list(items)))

    notice = {"type": "leaving_soon", "days_left": 3}
    svc = FeedService()
    for method in ("popular_on_letterboxd", "hybrid_picks", "because_you_watched", "hidden_gems", "niche_picks", "remember", "wildcard"):
        monkeypatch.setattr(svc, f"get_{method}_section", AsyncMock(return_value=None))
    monkeypatch.setattr(svc, "get_available_now_section", row(
        "available_now", FeedItem(id=1, title="Stays", contributors=[{"type": "watchlist"}]), FeedItem(id=2, title="Leaves", contributors=[{"type": "watchlist"}])))
    svc.engine = MagicMock(
        _get_anti_vector=AsyncMock(return_value=None), get_upcoming_section=AsyncMock(return_value=None),
        get_leaving_soon_section=row("leaving_soon", FeedItem(id=2, title="Leaves", contributors=[notice]), FeedItem(id=3, title="Other", contributors=[notice])))
    session = MagicMock(__aenter__=AsyncMock(return_value=AsyncMock()), __aexit__=AsyncMock(return_value=False))
    monkeypatch.setattr(feed_service, "AsyncSessionLocal", lambda: session)
    monkeypatch.setattr(feed_service, "_get_cached_section", AsyncMock(return_value=None))
    monkeypatch.setattr(feed_service, "_cache_section", AsyncMock())
    monkeypatch.setattr(feed_service, "ProviderService", lambda *_: None)
    monkeypatch.setattr(feed_service, "RecommendationService", lambda *_, **__: MagicMock(
        get_auteur_section=AsyncMock(return_value=None), get_cult_actor_section=AsyncMock(return_value=None)))

    feed = await svc.get_main_feed(1, "ES", [8], tmdb=None, qdrant=None, redis_client=object())
    rows = {s.id: s.items for s in feed.feed}
    assert [i.id for i in rows["available_now"]] == [2, 1]
    assert notice in rows["available_now"][0].contributors
    assert [i.id for i in rows["leaving_soon"]] == [3]


def test_because_you_watched_changes_every_day_and_never_repeats_a_saga():
    """2026-12-24: the row started from the same film until the library changed, and the first three anchors of
    one account were the three Dune films."""
    from services.recommendation_engine import anchors_of_the_day

    sagas = [10, 10, 10, None, 20, None, None, 30, None, None, None, None, None]
    scored = [(1 - i / 100, None, SimpleNamespace(tmdb_id=i, collection_id=c)) for i, c in enumerate(sagas)]
    days = [[m.tmdb_id for _, _, m in anchors_of_the_day(scored, day)] for day in range(10)]
    assert [d[0] for d in days] == [0, 3, 4, 5, 6] * 2
    # A day whose film gives nothing falls to the next one: the ten are always there.
    assert all(sorted(d) == [0, 3, 4, 5, 6, 7, 8, 9, 10, 11] for d in days)
    assert anchors_of_the_day([], 3) == []
