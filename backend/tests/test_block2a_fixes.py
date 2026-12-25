"""Hermetic tests for Block 2A security, Qdrant/search quality, and performance fixes."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest
from pydantic import ValidationError
from qdrant_client.models import Modifier


@pytest.mark.asyncio
async def test_omdb_client_uses_https():
    from services.omdb_client import OMDbClient

    client = OMDbClient(api_key="test-key", client=AsyncMock())
    assert client.base_url.startswith("https://")
    await client.aclose()


@pytest.mark.asyncio
async def test_provider_service_normalizes_country_code():
    from services.provider_service import ProviderService

    db = AsyncMock()
    res = Mock()
    res.scalars.return_value.all.return_value = []
    db.execute = AsyncMock(return_value=res)

    out = await ProviderService(db, Mock()).get_providers_batch([], country_code="us")
    assert out == {}

    db2 = AsyncMock()
    res_single = Mock()
    res_single.scalar_one_or_none.return_value = SimpleNamespace(
        providers=[{"provider_id": 8, "provider_name": "Netflix"}],
        last_updated=__import__("datetime").datetime.now(__import__("datetime").timezone.utc),
    )
    db2.execute = AsyncMock(return_value=res_single)
    providers = await ProviderService(db2, Mock()).get_providers(10, country_code="us")
    assert providers == [{"provider_id": 8, "provider_name": "Netflix"}]
    # Verify query parameter bound country uppercase ("US")
    stmt_compiled = db2.execute.call_args.args[0].compile()
    assert "US" in stmt_compiled.params.values()


def test_similar_multi_request_validates_country_code():
    from routers.similar import MultiSeedRequest

    with pytest.raises(ValidationError):
        MultiSeedRequest(tmdb_ids=[550], country_code="Spain")
    req = MultiSeedRequest(tmdb_ids=[550], country_code="gb")
    assert req.country_code == "gb"


@pytest.mark.asyncio
async def test_qdrant_init_collection_declares_lexical_sparse_vector():
    from services.qdrant_service import QdrantService

    q = QdrantService()
    q.client = AsyncMock()
    q.client.get_collections = AsyncMock(return_value=SimpleNamespace(collections=[]))
    q.client.get_aliases = AsyncMock(return_value=SimpleNamespace(aliases=[]))
    q.client.create_collection = AsyncMock()
    q.init_payload_indexes = AsyncMock()

    await q.init_collection()

    q.client.create_collection.assert_awaited_once()
    kwargs = q.client.create_collection.call_args.kwargs
    assert "lexical" in kwargs["sparse_vectors_config"]
    assert kwargs["sparse_vectors_config"]["lexical"].modifier == Modifier.IDF
    await q.aclose()


def test_magic_search_post_filter_rejects_excluded_movies():
    from services.magic_search_ranking import movie_passes_post_filter
    from services.nlp_search import MovieSearchIntent

    intent = MovieSearchIntent(semantic_query="concert film", reasoning="test")
    excluded = SimpleNamespace(
        is_excluded=True,
        is_adult=False,
        is_upcoming=False,
        mpaa_rating=None,
        oscar_wins=0,
        omdb_countries=None,
        omdb_languages=None,
        awards_text=None,
        vectorbox_score=80,
    )
    assert movie_passes_post_filter(excluded, intent) is False


@pytest.mark.asyncio
async def test_similar_movies_calibrates_scores_uses_none_for_fallback_and_batches_providers(monkeypatch):
    from routers.similar import get_similar_movies, limiter
    from utils.scoring import normalize_film_similarity_score

    monkeypatch.setattr(limiter, "enabled", False)

    local_movie = SimpleNamespace(
        id=401,
        tmdb_id=27205,
        title="Inception",
        overview="Dreams",
        genres=["Sci-Fi"],
        poster_path="/inc.jpg",
        year=2010,
        runtime=148,
        vote_average=8.4,
        vectorbox_score=89,
        imdb_rating=8.8,
        metacritic_rating=74,
        title_es="Origen",
        overview_es=None,
        cinematic_description=None,
    )
    source_movie = SimpleNamespace(
        id=400,
        tmdb_id=550,
        title="Fight Club",
        overview="Insomniac",
        genres=["Drama"],
        cinematic_description=None,
    )

    src_res = Mock()
    src_res.scalar_one_or_none.return_value = source_movie
    fallback_res = Mock()
    fallback_res.scalars.return_value.all.return_value = []
    id_res = Mock()
    id_res.all.return_value = [SimpleNamespace(id=401, tmdb_id=27205)]

    db = AsyncMock()
    db.execute = AsyncMock(side_effect=[src_res, fallback_res, id_res])

    qdrant = AsyncMock()
    qdrant.get_vector = AsyncMock(return_value=[0.1] * 768)
    qdrant.search_similar = AsyncMock(
        return_value=[{"movie_id": 27205, "score": 0.78, "metadata": {"tmdb_id": 27205}}]
    )

    tmdb = AsyncMock()
    tmdb.get_movie_recommendations = AsyncMock(
        return_value=[{"id": 9999, "title": "TMDB Pick", "overview": "X", "release_date": "2020-01-01", "vote_count": 100}]
    )

    captured_batch = []

    class FakeProviders:
        def __init__(self, _db, _tmdb):
            pass

        async def get_providers_batch(self, movie_ids, country_code="ES"):
            captured_batch.append((list(movie_ids), country_code))
            return {401: [{"provider_id": 8, "provider_name": "Netflix"}]}

    from starlette.requests import Request

    fake_req = Request({"type": "http", "method": "GET", "path": "/api/recommendations/similar/550", "headers": []})
    with patch("routers.similar._fetch_gated_similar_movies", AsyncMock(return_value={27205: local_movie})), \
         patch("routers.similar.ProviderService", FakeProviders):
        res = await get_similar_movies(
            request=fake_req,
            tmdb_id=550,
            background_tasks=Mock(),
            limit=12,
            country_code="us",
            current_user=None,
            db=db,
            tmdb=tmdb,
            qdrant=qdrant,
            embedding_service=Mock(),
        )

    recs = {r["movie_id"]: r for r in res["recommendations"]}
    assert recs[27205]["similarity_score"] == round(normalize_film_similarity_score(0.78))
    assert recs[27205]["streaming_providers"] == ["Netflix"]
    assert recs[9999]["similarity_score"] is None
    assert recs[9999]["streaming_providers"] == []
    assert captured_batch == [([401], "US")]


@pytest.mark.asyncio
async def test_feed_service_mget_skips_prefetch_when_all_cached():
    from models.schemas import FeedSection
    from services.feed_service import DISPLAY_ORDER, SECTION_CACHE_TTLS, FeedService

    # Pretend all cacheable sections hit Redis (all 12 active rows are cacheable).
    cached_values = [
        FeedSection(id=sid, title=sid, items=[]).model_dump_json()
        for sid in DISPLAY_ORDER
        if SECTION_CACHE_TTLS.get(sid, 3600) > 0
    ]
    fake_redis = AsyncMock()
    fake_redis.mget = AsyncMock(return_value=cached_values)

    svc = FeedService(qdrant=Mock(), embedding_service=Mock())
    svc.engine._get_anti_vector = AsyncMock()

    cm = MagicMock()
    fake_sess = AsyncMock()
    fake_sess.scalar = AsyncMock(return_value=False)
    cm.__aenter__ = AsyncMock(return_value=fake_sess)
    cm.__aexit__ = AsyncMock(return_value=False)

    with patch("services.feed_service.AsyncSessionLocal", return_value=cm), \
         patch("services.feed_service.get_excluded_tmdb_ids", AsyncMock(return_value=set())):
        await svc.get_main_feed(1, "ES", [], Mock(), Mock(), redis_client=fake_redis)

    fake_redis.mget.assert_awaited_once()
    svc.engine._get_anti_vector.assert_not_called()


@pytest.mark.asyncio
async def test_tmdb_client_rate_limit_reserves_sequential_slots():
    from services.tmdb_client import TMDBClient

    client = TMDBClient(client=AsyncMock())
    client.RATE_LIMIT_DELAY = 0.02
    sleeps = []

    async def fake_sleep(dur):
        sleeps.append(dur)

    with patch("services.tmdb_client.asyncio.sleep", side_effect=fake_sleep):
        await asyncio.gather(client._rate_limit(), client._rate_limit(), client._rate_limit())

    # Three concurrent calls serialize monotonically (2nd and 3rd wait ~0.02 and ~0.04)
    assert len(sleeps) >= 2
    assert max(sleeps) >= 0.03
    await client.close()


@pytest.mark.asyncio
async def test_directors_build_public_runs_single_catalogue_query():
    from routers.directors import _build_public

    film = SimpleNamespace(
        tmdb_id=10,
        title="Seven Samurai",
        title_es="Los siete samuráis",
        year=1954,
        poster_path="/ss.jpg",
        vectorbox_score=95.0,
        letterboxd_vote_count=900000,
        vote_count=3000,
        runtime=207,
        genres=["Action", "Drama"],
        cast=["Toshiro Mifune"],
        directors=["Akira Kurosawa"],
        writers=[],
        composers=[],
        cinematographers=[],
    )
    res = Mock()
    res.scalars.return_value.all.return_value = [film]
    db = AsyncMock()
    db.execute = AsyncMock(return_value=res)

    tmdb = AsyncMock()
    tmdb.get_person = AsyncMock(return_value=None)

    out = await _build_public("akira kurosawa", "popularity", 50, 0, "en", db, tmdb)
    assert db.execute.await_count == 1
    assert out["total"] == 1
    assert out["films"][0]["tmdb_id"] == 10
