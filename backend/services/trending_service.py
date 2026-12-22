import logging
import json
import os
from typing import List, Optional
from sqlalchemy.ext.asyncio import AsyncSession
import redis.asyncio as aioredis

from services.scraper_service import ScraperService
from services.movie_service import MovieService
from services.cache_service import get_shared_redis
from config import FEED_CACHE_VERSION

logger = logging.getLogger(__name__)

# Not versioned: it is scraped once a day, so a version bump would hide the row until the next scrape.
POPULAR_IDS_KEY = "cache:popular_letterboxd:ids"
TRENDING_WEEK_KEY = f"trending:{FEED_CACHE_VERSION}:letterboxd:week"

class TrendingService:
    def __init__(self, db: AsyncSession):
        self.db = db
        self._scraper: Optional[ScraperService] = None
        self._movie_service: Optional[MovieService] = None
        self._redis_url = os.getenv("REDIS_URL", "redis://localhost:6379")

    @property
    def scraper(self) -> ScraperService:
        if self._scraper is None:
            self._scraper = ScraperService()
        return self._scraper

    @property
    def movie_service(self) -> MovieService:
        if self._movie_service is None:
            self._movie_service = MovieService(self.db)
        return self._movie_service

    async def _get_redis(self) -> aioredis.Redis:
        return get_shared_redis(self._redis_url)

    async def get_popular_movie_items(self) -> List[dict]:
        """Fetch cached popular movie items with `{tmdb_id, letterboxd_rating}`.

        For legacy cache values (list of ints) or the older Redis list at
        `TRENDING_WEEK_KEY`, normalizes to dicts with `letterboxd_rating=None`
        so callers can write `it["letterboxd_rating"]` unconditionally.
        """
        r = await self._get_redis()
        data = await r.get(POPULAR_IDS_KEY)

        if not data:
            legacy_ids = await r.lrange(TRENDING_WEEK_KEY, 0, -1)
            return [{"tmdb_id": int(x), "letterboxd_rating": None} for x in legacy_ids]

        try:
            parsed = json.loads(data)
        except json.JSONDecodeError:
            return []

        if not parsed:
            return []

        # New schema: list of dicts
        if isinstance(parsed[0], dict):
            return [p for p in parsed if isinstance(p.get("tmdb_id"), int)]

        # Legacy schema: list of ints
        return [{"tmdb_id": int(x), "letterboxd_rating": None} for x in parsed if isinstance(x, int)]

    async def close(self):
        if self._movie_service is not None:
            await self._movie_service.close()
        if self._scraper is not None:
            await self._scraper.close()

    async def aclose(self):
        """Canonical full-cleanup alias — matches the other service clients."""
        await self.close()
