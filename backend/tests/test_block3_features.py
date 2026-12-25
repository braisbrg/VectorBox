"""Hermetic tests for Block 3 backend endpoints and MovieOfTheNight v4 expansions."""
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import Depends

from routers import movies as movies_router
from routers import recommendations as recs_router
from services.streaming_availability_client import StreamingAvailabilityClient


@pytest.mark.asyncio
async def test_user_state_exposes_letterboxd_review():
    class _FakeDBWithReview:
        async def execute(self, stmt):
            assert "review" in str(stmt).lower()
            row = SimpleNamespace(
                rating=4.5,
                is_watched=True,
                is_watchlist=False,
                is_liked=True,
                is_rejected=False,
                review="Crisp shadows and unforgettable pacing.",
                watched_date=date(2024, 5, 1),
                watch_count=2,
            )
            return SimpleNamespace(first=lambda: row)

    class _FakeDBEmpty:
        async def execute(self, _stmt):
            return SimpleNamespace(first=lambda: None)

    state = await movies_router._user_state(_FakeDBWithReview(), 10, 212)
    assert state["review"] == "Crisp shadows and unforgettable pacing."
    assert state["rating"] == 4.5
    assert (str(state["watched_date"]), state["from_app"]) == ("2024-05-01", False)

    empty = await movies_router._user_state(_FakeDBEmpty(), 10, 212)
    assert empty["review"] is None


from starlette.requests import Request as StarletteRequest


@pytest.mark.asyncio
async def test_watchlist_index_route_requires_auth_and_shapes_items(monkeypatch):
    import inspect
    from dependencies import get_current_user

    monkeypatch.setattr(recs_router.limiter, "enabled", False)

    route = next(r for r in recs_router.router.routes if getattr(r, "path", None) == "/watchlist/index")
    assert "GET" in route.methods
    sig = inspect.signature(recs_router.get_watchlist_index)
    assert sig.parameters["current_user"].default.dependency is get_current_user

    fake_movie = SimpleNamespace(
        tmdb_id=238,
        title="The Godfather",
        title_es="El padrino",
        year=1972,
        runtime=175,
        genres=["Drama", "Crime"],
        directors=["Francis Ford Coppola"],
        poster_path="/poster.jpg",
        vectorbox_score=96.0,
        overview="Patriarch transfers empire.",
        overview_es="El patriarca.",
    )
    provs = [
        {"provider_id": 8, "provider_name": "Netflix"},
        {"provider_id": 999, "provider_name": "Netflix Standard with Ads"},
    ]

    class _FakeDB:
        async def execute(self, _stmt):
            return SimpleNamespace(all=lambda: [(fake_movie, False, provs)])

    req = StarletteRequest({"type": "http", "method": "GET", "path": "/watchlist/index", "headers": [], "client": ("127.0.0.1", 1234)})
    user = SimpleNamespace(user_id=212)
    res = await recs_router.get_watchlist_index(
        req, current_user=user, country_code="es", include_watched=False, db=_FakeDB()
    )
    assert len(res["items"]) == 1
    item = res["items"][0]
    assert item["id"] == 238
    assert item["streaming_providers"] == ["Netflix"]
    assert item["streaming_provider_ids"] == [8]
    assert item["directors"] == ["Francis Ford Coppola"]


@pytest.mark.asyncio
async def test_motn_fetch_top_shows_and_country_services_parse_and_track_quota():
    client = StreamingAvailabilityClient(api_key="test-key")
    headers = {"X-Quota-Granted": "1000", "X-Quota-Used": "42"}

    top_payload = [
        {"tmdbId": "movie/603", "title": "The Matrix", "releaseYear": 1999},
        {"tmdbId": "tv/1399", "title": "Game of Thrones", "releaseYear": 2011},
        {"tmdbId": "movie/155", "title": "The Dark Knight", "releaseYear": 2008},
    ]
    country_payload = {
        "services": {
            "netflix": {"id": "netflix", "name": "Netflix", "homePage": "https://netflix.com"},
            "filmin": {"id": "filmin", "name": "Filmin", "homePage": "https://filmin.es"},
        }
    }

    async def fake_get(path, params=None):
        if path == "/shows/top":
            return httpx.Response(200, json=top_payload, headers=headers, request=httpx.Request("GET", path))
        return httpx.Response(200, json=country_payload, headers=headers, request=httpx.Request("GET", path))

    client._client.get = AsyncMock(side_effect=fake_get)
    try:
        top = await client.fetch_top_shows("ES", "netflix")
        assert [t["tmdb_id"] for t in top] == [603, 155]
        assert top[0]["rank"] == 1
        assert client.quota_granted == 1000
        assert client.quota_used == 42

        svcs = await client.fetch_country_services("ES")
        assert svcs["netflix"]["tmdb_provider_id"] == 8
        assert svcs["filmin"]["name"] == "Filmin"
        assert client.requests_made == 2
        assert client.errors == 0
    finally:
        await client.aclose()
