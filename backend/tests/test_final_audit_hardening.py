"""Hermetic regression tests for Phase B Wave 1 security & performance hardening."""
import io
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from models.schemas import FilteredSearchRequest
from services.cache_service import consume_ingest_budget
from services.data_processor import DataProcessor, _read_csv_rows
from services.rss_service import RSSService
from services.trending_service import TrendingService
from utils.countries import normalize_country_code


def test_read_csv_rows_enforces_row_budget():
    buf = io.BytesIO(b"Name,Year\nA,2000\nB,2001\nC,2002\n")
    with pytest.raises(HTTPException) as exc:
        _read_csv_rows(buf, row_budget=2)
    assert exc.value.status_code == 400
    assert DataProcessor.MAX_CSV_ROWS == 20_000


def test_country_code_allowlist_and_filtered_search_validation():
    assert normalize_country_code("es") == "ES"
    assert normalize_country_code("zz") == "ES"
    with pytest.raises(ValueError):
        normalize_country_code("zz", strict=True)
    assert FilteredSearchRequest(country_code="fr").country_code == "FR"
    with pytest.raises(ValidationError):
        FilteredSearchRequest(country_code="12")
    with pytest.raises(ValidationError):
        FilteredSearchRequest(country_code="ZZ")


@pytest.mark.asyncio
async def test_consume_ingest_budget_tracks_limit_and_sets_ttl():
    calls = []

    class _FakeRedis:
        def __init__(self):
            self.val = 0

        async def incrby(self, key, amount):
            self.val += amount
            calls.append(("incrby", key, amount))
            return self.val

        async def expire(self, key, ttl):
            calls.append(("expire", key, ttl))

    with patch("services.cache_service.get_shared_redis", return_value=_FakeRedis()):
        assert await consume_ingest_budget(7, count=2, limit=3, ttl=3600) is True
        assert await consume_ingest_budget(7, count=2, limit=3, ttl=3600) is False
    assert ("expire", "ingest_budget:7", 3600) in calls


@pytest.mark.asyncio
async def test_trending_and_rss_services_init_clients_lazily():
    ts = TrendingService(db=MagicMock())
    assert ts._scraper is None
    assert ts._movie_service is None
    await ts.aclose()

    rs = RSSService(db=MagicMock(), tmdb=MagicMock(), qdrant=MagicMock())
    assert rs._groq_client is None
    assert rs._movie_service is None
    await rs.aclose()


@pytest.mark.asyncio
async def test_security_headers_asgi_middleware_sets_required_headers():
    from main import _SecurityHeadersMiddleware

    sent = []

    async def dummy_app(_scope, _receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    mw = _SecurityHeadersMiddleware(dummy_app)
    await mw({"type": "http"}, AsyncMock(), lambda msg: _append(sent, msg))

    headers = dict(sent[0]["headers"])
    assert headers[b"x-frame-options"] == b"DENY"
    assert headers[b"x-content-type-options"] == b"nosniff"
    assert headers[b"referrer-policy"] == b"strict-origin-when-cross-origin"


async def _append(target, msg):
    target.append(msg)


def test_security_audit_torch_branch_checks_verdict_and_returncode():
    import pathlib

    src = pathlib.Path("scripts/security_audit.py").read_text(encoding="utf-8")
    assert "torch_saw_verdict" in src
    assert "t.returncode != 0" in src


@pytest.mark.asyncio
async def test_consume_ingest_budget_uses_atomic_lua_eval():
    eval_calls = []

    class _LuaRedis:
        async def eval(self, script, numkeys, key, count, ttl, limit):
            eval_calls.append((numkeys, key, count, ttl, limit, "EXPIRE" in script and "GET" in script))
            return 1 if count <= limit else 0

    with patch("services.cache_service.get_shared_redis", return_value=_LuaRedis()):
        assert await consume_ingest_budget(9, count=5, limit=10, ttl=3600) is True
        assert await consume_ingest_budget(9, count=12, limit=10, ttl=3600) is False
    assert eval_calls == [
        (1, "ingest_budget:9", 5, 3600, 10, True),
        (1, "ingest_budget:9", 12, 3600, 10, True),
    ]


@pytest.mark.asyncio
async def test_hybrid_reranking_enforces_full_quality_gate_on_preloaded_movies():
    from types import SimpleNamespace
    from services.recommendation_service import RecommendationService

    def _film(mid, *, excluded=False, adult=False, upcoming=False, year=2020, votes=500, vbs=80, runtime=110):
        return SimpleNamespace(
            id=mid, tmdb_id=mid + 1000, title=f"M{mid}", poster_path="/p.jpg", year=year, runtime=runtime,
            letterboxd_uri=None, vote_average=7.5, overview="ov", vectorbox_score=vbs, imdb_rating=7.5,
            metacritic_rating=75, title_es=None, overview_es=None, backdrop_path=None, directors=[f"D{mid}"],
            letterboxd_rating=None, genres=[],
            collection_id=None, is_excluded=excluded, is_adult=adult, is_upcoming=upcoming, vote_count=votes,
        )

    films = {
        1: _film(1, excluded=True),
        2: _film(2, adult=True),
        3: _film(3, upcoming=True),
        4: _film(4, year=None),
        5: _film(5, votes=5),
        6: _film(6, vbs=None),
        7: _film(7),
    }
    qdrant = MagicMock()
    qdrant.get_vectors_batch = AsyncMock(return_value={})
    svc = RecommendationService(db=MagicMock(), tmdb=MagicMock(), qdrant=qdrant)
    out = await svc.hybrid_reranking(
        {k: 0.1 for k in films}, "ES", None, movies_by_id=films, min_vbs=60
    )
    assert [it.id for it in out] == [1007]


@pytest.mark.asyncio
async def test_natural_language_search_forwards_cleared_filters():
    from starlette.requests import Request
    from routers.search import PublicSearchRequest, natural_language_search
    from models.schemas import TokenResponse

    captured = {}

    async def _fake_run(req, *_args, **_kwargs):
        captured["cleared_filters"] = req.cleared_filters
        return {"results": [], "intent": {}}

    req = PublicSearchRequest(query="noir", cleared_filters=["year_min"])
    user = TokenResponse(token="", user_id=1, username="u", has_data=True, letterboxd_username=None)
    http_req = Request({"type": "http", "method": "POST", "path": "/natural", "headers": [], "client": ("127.0.0.1", 1234)})
    with patch("routers.search._run_natural_search", side_effect=_fake_run):
        await natural_language_search.__wrapped__(
            request=http_req, search_req=req, current_user=user,
            db=MagicMock(), tmdb=MagicMock(), qdrant=MagicMock(),
            embedding_service=MagicMock(), redis=MagicMock(),
        )
    assert captured["cleared_filters"] == ["year_min"]


@pytest.mark.asyncio
async def test_auteur_signal_zero_norm_vector_does_not_misalign_scores():
    from types import SimpleNamespace
    from services.recommendation_service import RecommendationService

    cands = [
        SimpleNamespace(id=1, tmdb_id=101, directors=["Dir A"], vectorbox_score=75),
        SimpleNamespace(id=2, tmdb_id=102, directors=["Dir A"], vectorbox_score=75),
        SimpleNamespace(id=3, tmdb_id=103, directors=["Dir A"], vectorbox_score=75),
        SimpleNamespace(id=4, tmdb_id=104, directors=["Dir A"], vectorbox_score=75),
    ]
    vecs = {
        **{t: [1.0, 0.0] for t in (201, 202, 203, 204, 205)},
        101: [1.0, 0.0],
        102: [0.0, 0.0],  # zero norm in the middle
        103: [0.0, 1.0],  # orthogonal -> sim 0.0, must drop below AUTEUR_VIBE_MIN_SIM
        104: [0.99, 0.1], # high vibe -> must remain ranked ahead of 103
    }

    class _FakeDB:
        def __init__(self):
            self.n = 0

        async def execute(self, *_):
            self.n += 1
            if self.n == 1:
                return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: cands))
            return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: [201, 202, 203, 204, 205]))

    qdrant = MagicMock()
    qdrant.get_vectors_batch = AsyncMock(return_value=vecs)
    svc = RecommendationService(db=_FakeDB(), tmdb=MagicMock(), qdrant=qdrant)
    svc._compute_director_scores = AsyncMock(return_value={"Dir A": 4.0})
    out = await svc._compute_auteur_signal_raw(1, exclude_ids=set(), excluded_movie_ids=set(), precomputed_anti_vector=None)
    assert [m.tmdb_id for m in out] == [101, 104, 102]


def test_format_movie_result_does_not_leak_fallback_vbs():
    from types import SimpleNamespace
    from services.search_pipeline import _format_movie_result

    db_movie = SimpleNamespace(
        vectorbox_score=88, imdb_rating=8.2, metacritic_rating=84, title_es="T", overview_es="O"
    )
    res = _format_movie_result({"title": "T"}, 42, db_movie, 0.9, fallback_vbs=50)
    assert res["vectorbox_score"] == 88
    assert "fallback_vbs" not in res


@pytest.mark.asyncio
async def test_scraper_curl_cffi_returns_none_when_missing():
    import builtins
    from services.scraper_service import ScraperService

    real_import = builtins.__import__

    def _no_curl_cffi(name, *args, **kwargs):
        if name == "curl_cffi":
            raise ImportError("no curl_cffi")
        return real_import(name, *args, **kwargs)

    with patch.object(builtins, "__import__", side_effect=_no_curl_cffi):
        assert await ScraperService()._fetch_with_curl_cffi("https://letterboxd.com/film/dune/") is None


@pytest.mark.asyncio
async def test_hidden_gems_widening_clears_stale_affinity_scores():
    from types import SimpleNamespace
    from services.recommendation_engine import RecommendationEngine

    starved = [SimpleNamespace(id=1, tmdb_id=10, vectorbox_score=80, original_language="en")]
    widened = [
        SimpleNamespace(id=2, tmdb_id=20, vectorbox_score=80, original_language="en"),
        SimpleNamespace(id=3, tmdb_id=30, vectorbox_score=80, original_language="en"),
        # 2026-12-24: foreign films got x1.15, more than quality and affinity together could move, and all 70 gems of
        # seven accounts were foreign. The language is not a merit: this one ranks by its 75.
        SimpleNamespace(id=4, tmdb_id=40, vectorbox_score=75, original_language="fr"),
    ]
    calls = {"n": 0}

    class _FakeDB:
        async def execute(self, *_):
            calls["n"] += 1
            if calls["n"] == 1:
                return SimpleNamespace(scalar=lambda: 50)
            if calls["n"] == 2:
                return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: starved))
            return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: widened))

    qdrant = MagicMock()
    qdrant.search_similar = AsyncMock(return_value=[{"movie_id": 10, "score": 0.99}])
    qdrant.get_vectors_batch = AsyncMock(return_value={20: [0.0, 1.0], 30: [1.0, 0.0], 40: [1.0, 0.0]})
    eng = RecommendationEngine(qdrant=qdrant, embedding_service=MagicMock())
    captured = {}

    async def _fake_mmr(cands, *_a, **_kw):
        captured["order"] = [(c["tmdb_id"], round(c["score"], 3)) for c in cands]
        return cands

    eng._rerank_with_mmr = _fake_mmr
    with patch("services.recommendation_engine.hydrate_feed_items", AsyncMock(return_value=[])):
        await eng.get_hidden_gems_section(
            1, _FakeDB(), MagicMock(), set(), "ES", excluded_movie_ids=set(), user_center_vector=[1.0, 0.0]
        )
    # 30 has cosine 1.0 to center -> 0.86; 20 has cosine 0.0 -> 0.56 (not flat 0.5).
    assert captured["order"] == [(30, 0.86), (40, 0.825), (20, 0.56)]


@pytest.mark.asyncio
async def test_another_theme_is_the_next_one():
    """2026-12-24: the button moved the counter and building the row moved it again, so every press skipped a theme."""
    from types import SimpleNamespace
    from routers import recommendations
    from services import recommendation_engine as rec

    store = {}

    class _Redis:
        async def get(self, k):
            return store.get(k)

        async def setex(self, k, _ttl, v):
            store[k] = v

        async def scan(self, *_a, **_k):
            return 0, []

    db = AsyncMock()
    db.execute = AsyncMock(return_value=MagicMock(**{"scalars.return_value.all.return_value": []}))
    engine = rec.RecommendationEngine(qdrant=MagicMock(), embedding_service=MagicMock())

    async def shown():
        return (await engine.get_niche_picks_section(1, db, MagicMock(), set(), "ES", excluded_movie_ids=set())).title

    with patch.object(rec, "get_shared_redis", return_value=_Redis()), \
         patch.object(recommendations, "get_shared_redis", return_value=_Redis()):
        first = await shown()
        await recommendations.reroll_cluster.__wrapped__(request=MagicMock(), current_user=SimpleNamespace(user_id=1))
        second = await shown()

    titles = [t["title"] for t in rec.GLOBAL_THEMES]
    assert second == titles[(titles.index(first) + 1) % len(titles)]
