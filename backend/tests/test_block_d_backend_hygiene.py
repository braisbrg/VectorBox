"""Hermetic tests for Bloque D (pandas/requests removal, Qdrant refresh sync, RSS title guard, last_enriched stamp)."""
import asyncio
from datetime import date
import io
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
import zipfile

import pytest

from models.database import Movie
import routers.rss as rss_router
import scripts.backup_manager as backup_manager
import scripts.refresh_metadata as refresh_metadata
import scripts.restore_manager as restore_manager
import services.data_processor as data_processor_mod
from services.data_processor import DataProcessor
from services.movie_service import MovieService


def _make_zip(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return buf.getvalue()


@pytest.mark.asyncio
async def test_data_processor_zip_export_bom_and_edge_cases():
    raw_zip = _make_zip({
        "ratings.csv": (
            "\ufeffDate,Name,Year,Letterboxd URI,Rating\n"
            "2025-01-01,Parasite,2019,https://boxd.it/h264,5.0\n"
            "2025-01-02,Bad Inf,2020,https://boxd.it/inf,inf\n"
            "2025-01-03,Bad NaN,,https://boxd.it/nan,nan\n"
            ",   ,2020,,3.0\n"
        ).encode("utf-8"),
        "watchlist.csv": (
            "Date,Name,Year,Letterboxd URI\n"
            "2024-01-01,First Same Day,1999,https://letterboxd.com/film/first-same-day/\n"
            "2024-01-01,Second Same Day,2000,https://letterboxd.com/film/second-same-day/\n"
            ",Undated Entry,2001,https://letterboxd.com/film/undated-entry/\n"
        ).encode("utf-8"),
        "watched.csv": (
            "Date,Name,Year,Letterboxd URI\n"
            "2024-02-01,Solaris,1972,https://letterboxd.com/film/solaris/\n"
        ).encode("utf-8"),
        "diary.csv": (
            "Date,Name,Year,Letterboxd URI,Rating,Rewatch,Tags,Watched Date\n"
            "2026-01-10,Parasite,2019,https://boxd.it/h264,5.0,Yes,,2024-03-15\n"
            "2026-02-10,Parasite,2019,https://boxd.it/h264,5.0,Yes,,2025-07-20\n"
        ).encode("utf-8"),
        "reviews.csv": (
            "Date,Name,Year,Letterboxd URI,Rating,Rewatch,Review,Tags,Watched Date\n"
            "2026-02-10,Parasite,2019,https://boxd.it/h264,5.0,,Masterpiece,,2025-07-20\n"
        ).encode("utf-8"),
        "likes/films.csv": (
            "Date,Name,Year,Letterboxd URI\n"
            "2025-03-01,Parasite,2019,https://boxd.it/h264\n"
            "2025-03-02,Solaris,1972,https://letterboxd.com/film/solaris/\n"
        ).encode("utf-8"),
    })

    upload = SimpleNamespace(filename="export.zip")
    items, errors = await DataProcessor.process_zip_export(upload, raw_bytes=raw_zip)
    assert errors == []

    by_title = {it["title"]: it for it in items}
    parasite = by_title["Parasite"]
    assert parasite["rating"] == 5.0
    assert parasite["watch_count"] == 2
    assert parasite["watched_date"] == date(2025, 7, 20)
    assert parasite["review"] == "Masterpiece"
    assert parasite["is_liked"] is True

    assert by_title["Bad Inf"]["rating"] is None
    assert by_title["Bad NaN"]["rating"] is None
    assert by_title["Bad NaN"]["year"] is None
    assert by_title["Solaris"]["watched_date"] is None
    assert by_title["Solaris"]["is_liked"] is True
    assert "" not in by_title

    assert by_title["Second Same Day"]["watchlist_rank"] == 1
    assert by_title["First Same Day"]["watchlist_rank"] == 2
    assert by_title["Undated Entry"]["watchlist_rank"] == 3


@pytest.mark.asyncio
async def test_refresh_metadata_sync_refreshed_qdrant_payloads():
    m1 = Movie(
        tmdb_id=101, title="Film A", year=2020, vectorbox_score=80.0,
        production_companies=["A24"], genres=["Drama"], directors=["Dir A"],
        cast=["Actor A"], original_language="en",
    )
    m_missing = Movie(tmdb_id=None, title="No TMDB")

    qdrant = SimpleNamespace(
        COLLECTION_NAME="movies",
        client=SimpleNamespace(batch_update_points=AsyncMock()),
    )
    synced = await refresh_metadata.sync_refreshed_qdrant_payloads(qdrant, [m1, m_missing])
    assert synced == 1
    assert qdrant.client.batch_update_points.await_count == 1
    kwargs = qdrant.client.batch_update_points.await_args.kwargs
    assert kwargs["collection_name"] == "movies"
    assert kwargs["wait"] is True
    ops = kwargs["update_operations"]
    assert len(ops) == 1
    assert ops[0].set_payload.points == [101]
    assert ops[0].set_payload.payload["production_companies"] == ["A24"]


@pytest.mark.asyncio
async def test_enrich_movie_stamps_last_enriched_on_valid_miss_and_skips_outage():
    movie = SimpleNamespace(
        tmdb_id=999001,
        title="No IMDb Film",
        overview="Overview",
        genres=["Drama"],
        keywords=[],
        release_dates={},
        imdb_id=None,
        imdb_rating=None,
        vectorbox_score=None,
        last_enriched=None,
        cinematic_description="desc",
    )

    # Case A: valid TMDB details with empty imdb_id -> stamp last_enriched, commit, do NOT re-embed
    db_a = SimpleNamespace(commit=AsyncMock(), rollback=AsyncMock())
    tmdb_a = SimpleNamespace(get_movie_details=AsyncMock(return_value={"id": 999001, "imdb_id": ""}))
    qdrant_a = SimpleNamespace(upsert_movie_vector=AsyncMock())
    emb_a = MagicMock()
    svc_a = MovieService(db=db_a, tmdb=tmdb_a)
    svc_a._qdrant = qdrant_a
    svc_a._embedding = emb_a
    res_a = await svc_a.enrich_movie(movie, skip_qdrant=True)
    assert res_a is False
    assert db_a.commit.await_count == 1
    assert movie.last_enriched is not None
    assert qdrant_a.upsert_movie_vector.await_count == 0
    assert emb_a.generate_embedding.call_count == 0

    # Case B: TMDB outage returns None -> must NOT stamp last_enriched or commit
    movie.last_enriched = None
    db_b = SimpleNamespace(commit=AsyncMock(), rollback=AsyncMock())
    tmdb_b = SimpleNamespace(get_movie_details=AsyncMock(return_value=None))
    svc_b = MovieService(db=db_b, tmdb=tmdb_b)
    svc_b._qdrant = qdrant_a
    svc_b._embedding = emb_a
    res_b = await svc_b.enrich_movie(movie, skip_qdrant=True)
    assert res_b is False
    assert db_b.commit.await_count == 0
    assert movie.last_enriched is None


@pytest.mark.asyncio
async def test_resolve_watchlist_tmdb_id_skips_search_without_scraped_title(monkeypatch):
    import services.cache_service as cache_service
    import services.letterboxd_slug_cache as slug_cache

    monkeypatch.setattr(cache_service, "get_shared_redis", lambda: None)
    monkeypatch.setattr(slug_cache, "get_cached_tmdb_id", AsyncMock(return_value=None))

    scraper = SimpleNamespace(
        get_tmdb_id=AsyncMock(return_value=None),
        set_resolved_tmdb_id=AsyncMock(),
    )
    tmdb = SimpleNamespace(search_movie=AsyncMock())
    res = await rss_router._resolve_watchlist_tmdb_id(
        {"film_slug": "legacy-no-title", "year": 2021, "title": None},
        scraper,
        tmdb,
    )
    assert res is None
    assert tmdb.search_movie.await_count == 0
    scraper.set_resolved_tmdb_id.assert_awaited_once_with("legacy-no-title", None)


def test_block_d_removed_runtime_imports_from_pandas_and_requests():
    for mod in (data_processor_mod, backup_manager, restore_manager):
        mod_names = {getattr(val, "__name__", "") for val in vars(mod).values()}
        assert "pandas" not in mod_names
        assert "requests" not in mod_names
