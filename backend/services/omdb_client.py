"""OMDb API client and VBS v3-B scoring calculator."""
import asyncio
import json
import logging
import os
import re
from datetime import timedelta
from typing import List, Optional

import httpx
import redis.asyncio as redis

from models.external_schemas import OMDbResponse, VectorBoxBreakdown, VectorBoxScore
from services.cache_service import cache_get, cache_set

logger = logging.getLogger(__name__)
_OSCAR_WINS_RE = re.compile(r"won\s+(\d+)\s+oscar", re.IGNORECASE)


def parse_oscar_wins(awards: Optional[str]) -> int:
    """Extract Oscar win count from an OMDb free-text `Awards` string."""
    m = _OSCAR_WINS_RE.search(awards or "")
    return int(m.group(1)) if m else 0


def split_omdb_csv(value: Optional[str]) -> Optional[List[str]]:
    """Split an OMDb CSV field (skipping 'N/A' and empties); None if empty."""
    if not value or value == "N/A":
        return None
    return [p.strip() for p in value.split(",") if p.strip()] or None


class OMDbClient:
    MISS_CACHE_TTL = timedelta(days=30)
    STRETCH_FLOOR = 20.0
    STRETCH_CEIL = 99.0

    IMDB_P05, IMDB_P90, IMDB_P99 = 5.1, 7.8, 8.4
    TMDB_P05, TMDB_P90, TMDB_P99 = 5.4, 7.7, 8.28
    META_P05, META_P90, META_P99 = 30.0, 84.0, 96.0
    LB_P05, LB_P90, LB_P99 = 2.3, 3.9, 4.3

    CROWD_SOURCES = ("imdb", "tmdb", "letterboxd")
    MIN_CROWD_SOURCES = 2
    IMDB_PRIOR_M, IMDB_PRIOR_C = 2000, 6.69
    TMDB_PRIOR_M, TMDB_PRIOR_C = 200, 6.67
    LB_PRIOR_M, LB_PRIOR_C = 2000, 3.32

    def __init__(self, api_key: Optional[str] = None, client: httpx.AsyncClient = None):
        self.api_key = api_key or os.getenv("OMDB_API_KEY")
        self.base_url = "https://www.omdbapi.com/"
        self._external_client = client
        self.client = client or httpx.AsyncClient(timeout=10.0)
        self.redis_url = os.getenv("REDIS_URL", "redis://localhost:6379")
        self.redis_client: Optional[redis.Redis] = None
        self.cb_state = "CLOSED"
        self.cb_failure_count = 0
        self.cb_threshold = 3
        self.cb_reset_timeout = 60
        self.cb_last_failure_time = 0

    async def _get_redis(self) -> redis.Redis:
        if not self.redis_client:
            from services.cache_service import get_shared_redis
            self.redis_client = get_shared_redis(self.redis_url)
        return self.redis_client

    async def close(self):
        self.redis_client = None
        if not self._external_client:
            await self.client.aclose()

    async def aclose(self):
        """Canonical shutdown alias matching TMDB/Qdrant singletons."""
        await self.close()

    async def fetch_movie_data(self, imdb_id: str) -> Optional[OMDbResponse]:
        if not self.api_key or not imdb_id:
            return None
        r = await self._get_redis()
        miss_key = f"omdb:miss:{imdb_id}"
        if await cache_get(r, miss_key):
            return None
        now = asyncio.get_running_loop().time()
        if self.cb_state == "OPEN":
            if now - self.cb_last_failure_time > self.cb_reset_timeout:
                self.cb_state = "HALF-OPEN"
            else:
                return None
        try:
            response = await self.client.get(self.base_url, params={"apikey": self.api_key, "i": imdb_id, "plot": "short", "r": "json"})
            if response.status_code == 200:
                if self.cb_state != "CLOSED":
                    self.cb_state, self.cb_failure_count = "CLOSED", 0
                data = json.loads(response.content)
                if data.get("Response") == "True":
                    return OMDbResponse(**data)
                await cache_set(r, miss_key, self.MISS_CACHE_TTL, "1")
            else:
                logger.error(f"OMDb HTTP Error {response.status_code} for {imdb_id}")
                if response.status_code >= 500:
                    self._record_failure()
        except Exception as e:
            logger.error(f"Error fetching OMDb data for {imdb_id}: {e}")
            self._record_failure()
        return None

    def _record_failure(self):
        self.cb_failure_count += 1
        self.cb_last_failure_time = asyncio.get_running_loop().time()
        if self.cb_failure_count >= self.cb_threshold and self.cb_state != "OPEN":
            self.cb_state = "OPEN"
            logger.warning("OMDb Circuit Open. Skipping external calls.")

    @staticmethod
    def _bayesian_shrink(rating: float, votes: Optional[int], m: int, C: float) -> float:
        if votes is None or votes <= 0:
            return rating
        return (votes / (votes + m)) * rating + (m / (votes + m)) * C

    @classmethod
    def _stretch(cls, raw: float, p05: float, p90: float, p99: float) -> float:
        """Piecewise linear stretch: 0..p05->0..20, p05..p90->20..90, p90..p99->90..98, >=p99->99."""
        if raw <= 0:
            return 0.0
        if raw < p05:
            return (raw / p05) * cls.STRETCH_FLOOR
        if raw <= p90:
            return cls.STRETCH_FLOOR + ((raw - p05) / (p90 - p05)) * (90.0 - cls.STRETCH_FLOOR)
        if raw >= p99:
            return cls.STRETCH_CEIL
        return 90.0 + ((raw - p90) / (p99 - p90)) * 8.0

    @classmethod
    def calculate_vectorbox_score(
        cls,
        omdb_data: Optional[OMDbResponse],
        tmdb_vote_average: float,
        tmdb_vote_count: Optional[int] = None,
        imdb_vote_count: Optional[int] = None,
        letterboxd_rating: Optional[float] = None,
        letterboxd_vote_count: Optional[int] = None,
    ) -> VectorBoxScore:
        """Calculate VBS v3-B: Letterboxd (40%), IMDb (25%), Metacritic (20%), TMDB (15%)."""
        scores, weights, raw_scores = {}, {}, {}

        def _add(name: str, raw_val, weight: float, p05: float, p90: float, p99: float, votes=None, m=None, C=None, cast=float):
            try:
                val = cast(raw_val)
            except (ValueError, TypeError):
                return
            raw_scores[name] = val
            shrunk = cls._bayesian_shrink(float(val), votes, m, C) if (m is not None and C is not None) else float(val)
            scores[name] = cls._stretch(shrunk, p05, p90, p99)
            weights[name] = weight

        if letterboxd_rating is not None and (letterboxd_vote_count is None or letterboxd_vote_count >= 10):
            _add("letterboxd", letterboxd_rating, 0.40, cls.LB_P05, cls.LB_P90, cls.LB_P99, letterboxd_vote_count, cls.LB_PRIOR_M, cls.LB_PRIOR_C)
        if omdb_data and omdb_data.imdbRating and omdb_data.imdbRating != "N/A":
            _add("imdb", omdb_data.imdbRating, 0.25, cls.IMDB_P05, cls.IMDB_P90, cls.IMDB_P99, imdb_vote_count, cls.IMDB_PRIOR_M, cls.IMDB_PRIOR_C)
        effective_votes = max(tmdb_vote_count or 0, imdb_vote_count or 0, letterboxd_vote_count or 0)
        if tmdb_vote_average is not None and effective_votes >= 10 and (tmdb_vote_count or 0) >= 1:
            _add("tmdb", tmdb_vote_average, 0.15, cls.TMDB_P05, cls.TMDB_P90, cls.TMDB_P99, tmdb_vote_count, cls.TMDB_PRIOR_M, cls.TMDB_PRIOR_C)
        if omdb_data and omdb_data.Metascore and omdb_data.Metascore != "N/A":
            _add("meta", omdb_data.Metascore, 0.20, cls.META_P05, cls.META_P90, cls.META_P99, cast=int)

        breakdown = VectorBoxBreakdown(**{k: raw_scores.get(k) for k in ("imdb", "meta", "tmdb", "letterboxd")})
        total_weight = sum(weights.values())
        if total_weight == 0:
            return VectorBoxScore(score=None, breakdown=breakdown)
        shares = {src: w / total_weight for src, w in weights.items()}
        weighted_avg = sum(norm * shares[src] for src, norm in scores.items())
        crowd = sum(1 for src in scores if src in cls.CROWD_SOURCES)
        score = round(weighted_avg * (1.00 if crowd >= cls.MIN_CROWD_SOURCES else 0.85), 1)
        return VectorBoxScore(score=score, breakdown=breakdown, weights=shares)

    @classmethod
    def score_row(cls, movie) -> VectorBoxScore:
        """Compute VBS from columns stored on a Movie row (canonical writer path)."""
        stored = OMDbResponse(
            Response="True",
            imdbRating=str(movie.imdb_rating) if movie.imdb_rating is not None else None,
            Metascore=str(movie.metacritic_rating) if movie.metacritic_rating is not None else None,
            imdbVotes=str(movie.imdb_vote_count) if movie.imdb_vote_count else None,
        )
        return cls.calculate_vectorbox_score(
            stored, movie.vote_average,
            tmdb_vote_count=movie.vote_count, imdb_vote_count=movie.imdb_vote_count,
            letterboxd_rating=getattr(movie, "letterboxd_rating", None),
            letterboxd_vote_count=getattr(movie, "letterboxd_vote_count", None),
        )
