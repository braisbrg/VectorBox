"""Whoever joined with just a Letterboxd name never had taste groups (measured 2026-12-24).

Only a ZIP and the first ratings on the carousel built them. The same library of 938 films, brought
by sync, left the map and the profile with 0 groups; built by hand it has 4, and three rows of the
feed change. A library that kept growing by sync kept the groups of its last ZIP.
"""
import asyncio
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import BackgroundTasks

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from routers import movies, rss
from services import clustering_service

DAY = datetime(2026, 12, 1, tzinfo=timezone.utc)


@pytest.fixture
def library(monkeypatch):
    """A reader with `old` films enjoyed before the groups were built and `new` after; returns the rebuild."""
    rebuild = AsyncMock()

    def build(old, new, built=DAY):
        dates = [DAY - timedelta(days=9)] * old + [DAY + timedelta(days=9)] * new

        async def execute(statement):
            if "max(" in str(statement):
                return MagicMock(scalar=lambda: built)
            return MagicMock(scalars=lambda: MagicMock(all=lambda: dates))
        monkeypatch.setattr(clustering_service, "AsyncSessionLocal", lambda: MagicMock(
            __aenter__=AsyncMock(return_value=SimpleNamespace(execute=execute)), __aexit__=AsyncMock(return_value=False)))
        return rebuild

    monkeypatch.setattr(clustering_service.ClusteringService, "create_user_clusters", rebuild)
    monkeypatch.setattr("services.cache_service.invalidate_user_cache", AsyncMock())
    monkeypatch.setattr("services.llm_models.create_async_llm_client", lambda: None)
    return build


@pytest.mark.asyncio
@pytest.mark.parametrize("old, new, built, expected", [
    (8, 0, None, 1),     # joined by sync: never had groups
    (4, 0, None, 0),     # too few to say anything
    (238, 11, DAY, 0),   # a normal month
    (238, 30, DAY, 1),   # a tenth is new
    (20, 4, DAY, 0),     # a small library is not regrouped at every film
    (20, 5, DAY, 1),
])
async def test_groups_are_built_when_enough_is_new(library, old, new, built, expected):
    rebuild = library(old, new, built)
    await clustering_service.regroup_if_grown(7, MagicMock())
    assert rebuild.await_count == expected


@pytest.mark.asyncio
async def test_ratings_in_a_row_build_them_once(library):
    rebuild = library(8, 0, None)

    async def slow(*_args, **_kwargs):
        await asyncio.sleep(0.01)
    rebuild.side_effect = slow
    await asyncio.gather(*(clustering_service.regroup_if_grown(7, MagicMock()) for _ in range(4)))
    assert rebuild.await_count == 1


@pytest.mark.asyncio
async def test_a_sync_and_a_rating_ask_for_it(monkeypatch):
    asked = AsyncMock()
    monkeypatch.setattr(rss, "regroup_if_grown", asked)
    monkeypatch.setattr(movies, "regroup_if_grown", asked)

    db = MagicMock(commit=AsyncMock(), rollback=AsyncMock(), scalar=AsyncMock(return_value=0),
                   execute=AsyncMock(return_value=MagicMock()))
    monkeypatch.setattr("config.AsyncSessionLocal", lambda: MagicMock(
        __aenter__=AsyncMock(return_value=db), __aexit__=AsyncMock(return_value=False)))
    page = AsyncMock(return_value=([], False, 0))
    monkeypatch.setattr(rss, "ScraperService", lambda: SimpleNamespace(_scrape_listing_page=page, close=AsyncMock()))
    monkeypatch.setattr(rss, "RSSService", lambda *_a, **_k: SimpleNamespace(
        sync_items=AsyncMock(), sync_user_rss=AsyncMock(), aclose=AsyncMock()))
    for name, value in (("_unseen_diary_viewings", []), ("_sync_unlogged_films", {}), ("_invalidate_feed_cache", None),
                        ("_watched_count", 0), ("_reconcile_watchlist_removals", 0)):
        monkeypatch.setattr(rss, name, AsyncMock(return_value=value))
    monkeypatch.setattr("services.cache_service.get_shared_redis", lambda *_: AsyncMock(get=AsyncMock(return_value=None)))
    monkeypatch.setattr("services.onboarding_service.maybe_complete_onboarding", AsyncMock())
    await rss._run_sync_background(7, "someone", MagicMock())
    assert asked.await_args.args[0] == 7

    asked.reset_mock()
    monkeypatch.setattr("services.cache_service.invalidate_user_cache", AsyncMock())
    monkeypatch.setattr(movies, "maybe_complete_onboarding", AsyncMock())
    tasks = BackgroundTasks()
    await movies.rate_movie.__wrapped__(
        request=MagicMock(), tmdb_id=603, payload=movies.RateMovieRequest(rating=4.5), background_tasks=tasks,
        db=db, current_user=SimpleNamespace(user_id=9), tmdb=MagicMock(), qdrant=MagicMock())
    await tasks()
    assert asked.await_args.args[0] == 9
