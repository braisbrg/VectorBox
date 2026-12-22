"""2026-12-22: raising FEED_CACHE_VERSION from v3 to v4 made "Popular on Letterboxd" vanish from
the feed. The list is scraped once a day and was stored under the feed's version, so the new version
looked for it where nothing would be until the next midnight."""
import json
import runpy
from unittest.mock import AsyncMock

import pytest

import config


@pytest.mark.asyncio
async def test_a_feed_cache_bump_keeps_the_popular_list(monkeypatch):
    before = runpy.run_path("services/trending_service.py")
    monkeypatch.setattr(config, "FEED_CACHE_VERSION", "v-next")
    after = runpy.run_path("services/trending_service.py")

    stored = {before["POPULAR_IDS_KEY"]: json.dumps([{"tmdb_id": 11, "letterboxd_rating": 4.1}])}
    redis = AsyncMock(get=AsyncMock(side_effect=stored.get), lrange=AsyncMock(return_value=[]))
    service = after["TrendingService"](db=None)
    monkeypatch.setattr(service, "_get_redis", AsyncMock(return_value=redis))

    assert [m["tmdb_id"] for m in await service.get_popular_movie_items()] == [11]
