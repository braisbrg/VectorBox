"""Hermetic regression tests for Gemini enrichment routing and Letterboxd -> TMDB hardening."""
import asyncio
import io
import zipfile
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest


def _make_zip_bytes(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in files.items():
            zf.writestr(name, content)
    return buf.getvalue()


def test_data_processor_skips_blank_rows_and_preserves_raw_short_uri():
    from services.data_processor import DataProcessor

    assert DataProcessor._get_key({"Name": ""}) == ""
    assert DataProcessor._get_key({"Name": "   "}) == ""
    assert DataProcessor._get_key({"Name": float("nan"), "Year": 2020}) == ""

    raw_zip = _make_zip_bytes({
        "ratings.csv": (
            "Date,Name,Year,Letterboxd URI,Rating\n"
            "2026-10-01,,2020,https://boxd.it/EMPTY,4.0\n"
            "2026-10-02,Lullaby,2022,https://boxd.it/LULL,4.5\n"
            "2026-10-03,Aftersun,2022,https://letterboxd.com/film/aftersun/,5.0\n"
        )
    })
    upload = SimpleNamespace(filename="letterboxd-export.zip")
    movies, errors = asyncio.run(DataProcessor.process_zip_export(upload, raw_bytes=raw_zip))

    assert errors == []
    by_title = {m["title"]: m for m in movies}
    assert set(by_title.keys()) == {"Lullaby", "Aftersun"}
    assert by_title["Lullaby"]["letterboxd_uri"] is None
    assert by_title["Lullaby"]["raw_letterboxd_uri"] == "https://boxd.it/LULL"
    assert by_title["Aftersun"]["letterboxd_uri"] == "https://letterboxd.com/film/aftersun/"
    assert by_title["Aftersun"]["raw_letterboxd_uri"] == "https://letterboxd.com/film/aftersun/"


def test_upload_pipeline_passes_raw_uri_and_attaches_canonical_uri(monkeypatch):
    import services.upload_pipeline as up

    class _FakeDb:
        def __init__(self, existing_movie):
            self._existing = existing_movie
            self.committed = False

        async def execute(self, stmt):
            sql = str(stmt)
            if "WHERE movies.letterboxd_uri" in sql:
                return SimpleNamespace(
                    scalars=lambda: SimpleNamespace(first=lambda: None),
                    scalar_one_or_none=lambda: None,
                )
            if "WHERE movies.tmdb_id" in sql:
                return SimpleNamespace(scalar_one_or_none=lambda: self._existing)
            return SimpleNamespace(scalar_one_or_none=lambda: None)

        async def commit(self):
            self.committed = True

        async def rollback(self):
            pass

        async def close(self):
            pass

    class _SessionCtx:
        def __init__(self, db):
            self._db = db

        async def __aenter__(self):
            return self._db

        async def __aexit__(self, *args):
            return False

    existing = SimpleNamespace(
        id=42,
        tmdb_id=835504,
        title="Lullaby",
        letterboxd_uri=None,
        cinematic_description="ok",
    )
    fake_db = _FakeDb(existing)
    monkeypatch.setattr(up, "AsyncSessionLocal", lambda: _SessionCtx(fake_db))
    monkeypatch.setattr(up.MovieService, "enrich_movie", AsyncMock(return_value=False))

    seen_uris = []

    async def _fake_resolve(title, year, uri, tmdb_client):
        seen_uris.append(uri)
        return 835504

    monkeypatch.setattr(up, "resolve_tmdb_id", _fake_resolve)

    # First: short raw_letterboxd_uri forwarded to resolve_tmdb_id when canonical URI is None.
    res_short = asyncio.run(
        up.process_single_movie(
            {
                "title": "Lullaby",
                "year": 2022,
                "letterboxd_uri": None,
                "raw_letterboxd_uri": "https://boxd.it/LULL",
            },
            tmdb_client=MagicMock(),
            groq_client=None,
        )
    )
    assert seen_uris == ["https://boxd.it/LULL"]
    assert res_short == (42, False)

    # Second: canonical URI gets attached to existing DB row matched by tmdb_id.
    res_canon = asyncio.run(
        up.process_single_movie(
            {
                "title": "Lullaby",
                "year": 2022,
                "letterboxd_uri": "https://letterboxd.com/film/cinco-lobitos/",
                "raw_letterboxd_uri": "https://letterboxd.com/film/cinco-lobitos/",
            },
            tmdb_client=MagicMock(),
            groq_client=None,
        )
    )
    assert res_canon == (42, False)
    assert existing.letterboxd_uri == "https://letterboxd.com/film/cinco-lobitos/"
    assert fake_db.committed is True


def test_tmdb_strict_rejects_undated_stub_and_rescues_plus_minus_one_year():
    from services.tmdb_client import TMDBClient, pick_search_result

    undated = [{"id": 999999, "title": "Aftersun", "original_title": "Aftersun", "release_date": ""}]
    assert pick_search_result(undated, "Aftersun", 2022, strict=True) is None

    store = {}
    client = TMDBClient()
    client._get_redis = AsyncMock(
        return_value=SimpleNamespace(
            get=AsyncMock(side_effect=lambda k: store.get(k)),
            setex=AsyncMock(side_effect=lambda k, ttl, v: store.__setitem__(k, v)),
        )
    )

    calls = []

    async def _fake_make_request(path, params):
        calls.append(dict(params))
        if "year" in params:
            return {"results": []}
        return {
            "results": [
                {"id": 438631, "title": "Dune", "original_title": "Dune", "release_date": "2021-09-15"}
            ]
        }

    client._make_request = _fake_make_request
    picked = asyncio.run(client.search_movie("Dune", 2020, strict=True))

    assert picked is not None
    assert picked["id"] == 438631
    assert len(calls) == 2
    assert calls[0] == {"query": "Dune", "include_adult": "false", "year": 2020}
    assert calls[1] == {"query": "Dune", "include_adult": "false"}


def test_rss_fetch_normalizes_user_film_uri_and_tolerates_bad_year(monkeypatch):
    from services.rss_service import RSSService

    rss_xml = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:letterboxd="https://letterboxd.com" xmlns:tmdb="https://themoviedb.org">
  <channel>
    <item>
      <title>Past Lives, 2023</title>
      <link>https://letterboxd.com/alice/film/past-lives/</link>
      <letterboxd:filmTitle>Past Lives</letterboxd:filmTitle>
      <letterboxd:filmYear>not-a-year</letterboxd:filmYear>
      <letterboxd:watchedDate>2026-11-01</letterboxd:watchedDate>
      <tmdb:movieId>666277</tmdb:movieId>
    </item>
  </channel>
</rss>"""

    async def _fake_get(self, url, **kwargs):
        return httpx.Response(200, text=rss_xml, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx.AsyncClient, "get", _fake_get)

    svc = RSSService(db=MagicMock(), tmdb=MagicMock(), qdrant=MagicMock(), embedding_service=MagicMock())
    items = asyncio.run(svc.fetch_user_rss("alice"))

    assert len(items) == 1
    assert items[0]["uri"] == "https://letterboxd.com/film/past-lives/"
    assert items[0]["tmdb_id"] == 666277
    assert items[0].get("year") is None


def test_rss_sync_never_deletes_same_day_rows_and_handles_ambiguous_title(monkeypatch):
    from services.rss_service import RSSService

    executed_sql = []

    class _SyncDb:
        async def execute(self, stmt):
            sql = str(stmt)
            executed_sql.append(sql)
            # Duplicate title+year candidates: return 2 fake movies -> must NOT raise MultipleResultsFound.
            if "WHERE lower(movies.title)" in sql:
                m1 = SimpleNamespace(id=101, tmdb_id=1010, title="The Hunt", year=2012, letterboxd_uri=None, last_enriched=None)
                m2 = SimpleNamespace(id=102, tmdb_id=1020, title="The Hunt", year=2012, letterboxd_uri=None, last_enriched=None)
                return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: [m1, m2]))
            return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: []))

        async def commit(self):
            pass

        async def rollback(self):
            pass

    db = _SyncDb()
    svc = RSSService(db=db, tmdb=MagicMock(), qdrant=MagicMock(), embedding_service=MagicMock())
    svc.movie_service = SimpleNamespace(
        get_or_create_movie=AsyncMock(return_value=None),
        enrich_movie=AsyncMock(),
    )

    from datetime import date
    same_day = date(2026, 11, 1)
    monkeypatch.setattr(
        svc,
        "fetch_user_rss",
        AsyncMock(
            return_value=[
                {
                    "title": "The Hunt",
                    "year": 2012,
                    "uri": "https://letterboxd.com/film/the-hunt-2012/",
                    "tmdb_id": None,
                    "watched_date": same_day,
                    "rating": 4.0,
                    "rewatch": False,
                    "is_liked": False,
                }
            ]
        ),
    )

    stats = asyncio.run(svc.sync_user_rss("alice", user_id=7))
    assert stats["errors"] == 1
    assert not any(sql.lstrip().upper().startswith("DELETE") for sql in executed_sql)


def test_watchlist_resolver_respects_negative_slug_cache_miss(monkeypatch):
    import routers.rss as rss_router
    import services.cache_service as cache_svc
    import services.letterboxd_slug_cache as slug_cache

    monkeypatch.setattr(cache_svc, "get_shared_redis", lambda: SimpleNamespace())
    tmdb = SimpleNamespace(search_movie=AsyncMock(return_value={"id": 999}))

    # Cached "MISS" before scraping: never scrape and never fuzzy-search TMDB.
    scraper_1 = SimpleNamespace(
        get_tmdb_id=AsyncMock(return_value=None),
        set_resolved_tmdb_id=AsyncMock(),
    )
    monkeypatch.setattr(slug_cache, "get_cached_tmdb_id", AsyncMock(return_value="MISS"))
    res_1 = asyncio.run(
        rss_router._resolve_watchlist_tmdb_id(
            {"film_slug": "chernobyl", "title": "Chernobyl", "year": 2019},
            scraper_1,
            tmdb,
        )
    )
    assert res_1 is None
    assert scraper_1.get_tmdb_id.await_count == 0
    assert tmdb.search_movie.await_count == 0

    # Cache cold (None) -> scraper writes "MISS" -> post-scrape cache check sees "MISS" -> never fuzzy-search TMDB.
    scraper_2 = SimpleNamespace(
        get_tmdb_id=AsyncMock(return_value=None),
        set_resolved_tmdb_id=AsyncMock(),
    )
    monkeypatch.setattr(
        slug_cache,
        "get_cached_tmdb_id",
        AsyncMock(side_effect=[None, "MISS"]),
    )
    res_2 = asyncio.run(
        rss_router._resolve_watchlist_tmdb_id(
            {"film_slug": "chernobyl", "title": "Chernobyl", "year": 2019},
            scraper_2,
            tmdb,
        )
    )
    assert res_2 is None
    assert scraper_2.get_tmdb_id.await_count == 1
    assert tmdb.search_movie.await_count == 0


def test_cinematic_enricher_prefers_gemini_only_when_enabled_and_falls_back(monkeypatch):
    import services.cinematic_enricher as ce

    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")

    gemini_calls = []

    async def _fake_gemini(*args, **kwargs):
        gemini_calls.append(kwargs)
        return (
            "Psychological portrait of grief in stark winter rural framing. Themes: mourning, isolation. Audience: Arthouse drama fans.",
            "gemini-3.8-flash",
        )

    groq_client = MagicMock()
    groq_client.chat.completions.create = AsyncMock(
        return_value=SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content="Fallback Groq cinematic description. Themes: grief, family. Audience: Indie drama fans."
                    )
                )
            ]
        )
    )

    monkeypatch.setattr(ce, "generate_cinematic_description_gemini", _fake_gemini)

    base_kwargs = dict(
        title="Aftersun",
        overview="A woman reflects on the shared joy and private melancholy of a holiday with her father twenty years earlier.",
        genres=["Drama"],
        keywords=["grief"],
        directors=["Charlotte Wells"],
        cast=["Paul Mescal"],
        year=2022,
        groq_client=groq_client,
    )

    # 1. prefer_gemini=False keeps mocked groq_client unit tests offline.
    out_offline, model_offline = asyncio.run(
        ce.generate_cinematic_description(**base_kwargs, prefer_gemini=False)
    )
    assert out_offline and out_offline.startswith("Fallback Groq")
    assert model_offline is not None
    assert gemini_calls == []

    # 2. prefer_gemini=True uses Gemini and forwards v3.2 kwargs.
    out_gemini, model_gemini = asyncio.run(
        ce.generate_cinematic_description(
            **base_kwargs,
            original_language="en",
            countries=["United Kingdom", "United States"],
            runtime=102,
            mpaa_rating="R",
            tagline="Memory fades.",
            overview_alt="Una mujer recuerda sus vacaciones.",
            prefer_gemini=True,
        )
    )
    assert out_gemini and "Psychological portrait" in out_gemini
    assert model_gemini == "gemini-3.8-flash"
    assert len(gemini_calls) == 1
    assert gemini_calls[0]["original_language"] == "en"
    assert gemini_calls[0]["runtime"] == 102
    assert gemini_calls[0]["mpaa_rating"] == "R"
    assert gemini_calls[0]["tagline"] == "Memory fades."
    assert gemini_calls[0]["overview_alt"] == "Una mujer recuerda sus vacaciones."

    # 3. If Gemini returns (None, None), fallback hits groq_client cleanly.
    monkeypatch.setattr(
        ce, "generate_cinematic_description_gemini", AsyncMock(return_value=(None, None))
    )
    out_fallback, model_fallback = asyncio.run(
        ce.generate_cinematic_description(**base_kwargs, prefer_gemini=True)
    )
    assert out_fallback and out_fallback.startswith("Fallback Groq")
    assert model_fallback is not None


def test_reset_profiles_calls_close_shared_redis_with_zero_args(monkeypatch):
    import scripts.reset_profiles as rp

    class _FakeDb:
        async def execute(self, stmt):
            return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: []))

        async def commit(self):
            pass

    class _Ctx:
        async def __aenter__(self):
            return _FakeDb()

        async def __aexit__(self, *args):
            return False

    fake_qdrant = SimpleNamespace(aclose=AsyncMock())
    monkeypatch.setattr(rp, "AsyncSessionLocal", lambda: _Ctx())
    monkeypatch.setattr(rp, "QdrantService", lambda: fake_qdrant)
    monkeypatch.setattr(rp, "get_shared_redis", lambda *a, **kw: SimpleNamespace())
    monkeypatch.setattr(rp, "scan_and_delete", AsyncMock(return_value=0))
    monkeypatch.setattr(rp, "create_async_llm_client", lambda: None)

    with patch.object(rp, "close_shared_redis", new_callable=AsyncMock) as mock_close:
        asyncio.run(rp.reset_profiles(force=True, recluster=True))
        mock_close.assert_awaited_once_with()
    fake_qdrant.aclose.assert_awaited_once_with()
