import httpx
import os
import logging
import orjson
import re
from datetime import timedelta
from typing import Optional, Dict, Any, Union, List
import redis.asyncio as redis
from models.external_schemas import OMDbResponse, VectorBoxScore, VectorBoxBreakdown

logger = logging.getLogger(__name__)


_OSCAR_WINS_RE = re.compile(r"won\s+(\d+)\s+oscar", re.IGNORECASE)


def parse_oscar_wins(awards: Optional[str]) -> int:
    """Extract Oscar win count from an OMDb `Awards` string.

    OMDb format is free text, e.g.:
      "Won 11 Oscars. 33 wins & 41 nominations total"
      "Nominated for 3 BAFTA Film Awards. 5 wins & 12 nominations total"
      "1 win & 5 nominations total"

    Returns 0 if no Oscar-win pattern matches (covers nominees and non-Oscar awards).
    """
    if not awards:
        return 0
    m = _OSCAR_WINS_RE.search(awards)
    return int(m.group(1)) if m else 0


def split_omdb_csv(value: Optional[str]) -> Optional[List[str]]:
    """Split an OMDb comma-separated field (e.g. Country, Language) into a
    list, skipping the literal 'N/A' and empties. Returns None when there is
    nothing to store, so callers can use the value to decide whether to write."""
    if not value or value == "N/A":
        return None
    parts = [p.strip() for p in value.split(",") if p.strip()]
    return parts or None

class OMDbClient:
    MISS_CACHE_TTL = timedelta(days=30)

    def __init__(self, api_key: Optional[str] = None, client: httpx.AsyncClient = None):
        self.api_key = api_key or os.getenv("OMDB_API_KEY")
        self.base_url = "https://www.omdbapi.com/"
        self._external_client = client
        self.client = client if client else httpx.AsyncClient(timeout=10.0)
        self.redis_url = os.getenv("REDIS_URL", "redis://localhost:6379")
        self.redis_client: Optional[redis.Redis] = None

        # [RESILIENCE] Circuit Breaker
        self.cb_state = "CLOSED"
        self.cb_failure_count = 0
        self.cb_threshold = 3
        self.cb_reset_timeout = 60
        self.cb_last_failure_time = 0

    async def _get_redis(self) -> redis.Redis:
        if not self.redis_client:
            self.redis_client = redis.from_url(
                self.redis_url, encoding="utf-8", decode_responses=True
            )
        return self.redis_client

    async def close(self):
        if self.redis_client:
            await self.redis_client.close()
            self.redis_client = None
        if not self._external_client:
            await self.client.aclose()

    async def aclose(self):
        """Canonical full-cleanup alias — matches TMDB/Qdrant/Trakt.

        dependencies.close_services() calls aclose() on every singleton; without
        this, OMDb raised AttributeError on shutdown and leaked its connections.
        """
        await self.close()

    async def fetch_movie_data(self, imdb_id: str) -> Optional[OMDbResponse]:
        """
        Fetch movie data from OMDb by IMDb ID using connection pool.
        Returns Pydantic model OMDbResponse or None.
        """
        if not self.api_key or not imdb_id:
            return None

        # Negative cache: skip known-missing IDs (refreshed every 30d).
        r = await self._get_redis()
        miss_key = f"omdb:miss:{imdb_id}"
        if await r.get(miss_key):
            return None

        # [RESILIENCE] Circuit Breaker Check
        import asyncio
        current_time = asyncio.get_running_loop().time()
        if self.cb_state == "OPEN":
            if current_time - self.cb_last_failure_time > self.cb_reset_timeout:
                logger.info("OMDb Circuit Breaker entering HALF-OPEN state.")
                self.cb_state = "HALF-OPEN"
            else:
                return None

        try:
            # [ZERO-LEAK] Params passed per request
            params={
                "apikey": self.api_key,
                "i": imdb_id,
                "plot": "short",
                "r": "json"
            }
            
            response = await self.client.get(self.base_url, params=params)
            
            if response.status_code == 200:
                # Success - Reset Circuit Breaker
                if self.cb_state != "CLOSED":
                    logger.info("OMDb Circuit Breaker recovered (CLOSED).")
                    self.cb_state = "CLOSED"
                    self.cb_failure_count = 0

                # [PERFORMANCE] orjson
                data = orjson.loads(response.content)
                if data.get("Response") == "True":
                    # Validate with Pydantic
                    return OMDbResponse(**data)
                else:
                    # Expected coverage gap (new/obscure film). Cache the miss
                    # for 30 days so we stop re-asking OMDb and stop spamming logs.
                    await r.setex(miss_key, self.MISS_CACHE_TTL, "1")
                    logger.info(f"OMDb miss for {imdb_id}: {data.get('Error')} (cached 30d)")
            else:
                logger.error(f"OMDb HTTP Error {response.status_code} for {imdb_id}")
                if response.status_code >= 500:
                    self._record_failure()
                    
        except Exception as e:
            logger.error(f"Error fetching OMDb data for {imdb_id}: {e}")
            self._record_failure()
            
        return None

    def _record_failure(self):
        """Record a failure and optionally open the circuit"""
        import asyncio
        current_time = asyncio.get_running_loop().time()
        self.cb_failure_count += 1
        self.cb_last_failure_time = current_time
        
        if self.cb_failure_count >= self.cb_threshold:
            if self.cb_state != "OPEN":
                self.cb_state = "OPEN"
                logger.warning("OMDb Circuit Open. Skipping external calls.")

    # Calibration constants — derived from actual catalog distribution (n≈7400).
    # Three-segment piecewise linear stretch (symmetric):
    #   0 ≤ raw < p05    → linear 0..20 (sub-floor differentiation)
    #   p05 ≤ raw ≤ p90  → linear 20..90 (broad meaningful range)
    #   p90 < raw ≤ p99  → linear 90..98 (compressed, diminishing returns)
    #   raw > p99         → STRETCH_CEIL (99) — natural ceiling, no hard cap
    #
    # The compressed top segment prevents flat-ceiling pile-up; the linear
    # sub-floor segment prevents the equivalent flat-floor at 20 (where the
    # worst-of-the-worst — Snow White 2025, Batman & Robin, Madame Web —
    # collided indistinguishably).
    STRETCH_FLOOR = 20.0
    STRETCH_CEIL = 99.0

    # Per-source p05 / p90 / p99 from catalog (data-driven, computed from BD)
    IMDB_P05, IMDB_P90, IMDB_P99 = 5.1, 7.8, 8.4
    TMDB_P05, TMDB_P90, TMDB_P99 = 5.4, 7.7, 8.28
    META_P05, META_P90, META_P99 = 30.0, 84.0, 96.0

    # Coverage factor. Counts ONLY the sources that carry votes (IMDb, TMDB):
    # 2 → 1.00, fewer → 0.85. It exists to stop a TMDb-only documentary riding a
    # single high vote_average to the cap — thin data, not thin criticism.
    # Metacritic deliberately does NOT count. Its absence means Metacritic never
    # reviewed the film, and that is an era/geography artifact, not a data gap:
    # coverage is 22% pre-1960 vs ~60% post-1995, and 19% of the films it covers
    # are non-English vs 53% of the ones it misses. Counting it taxed old and
    # foreign cinema — measured 2026-08-17, The Great Dictator (258k IMDb votes)
    # was losing 5% for "lacking cross-source validation".
    CROWD_SOURCES = ("imdb", "tmdb")

    # Bayesian shrinkage priors. The 'm' parameter is the prior strength
    # (catalog-mean votes equivalent); larger m pulls low-vote movies harder
    # toward the global mean C.
    IMDB_PRIOR_M = 2000   # IMDb has wide vote distribution (50 to millions)
    IMDB_PRIOR_C = 6.69   # Catalog mean IMDb rating
    TMDB_PRIOR_M = 200    # TMDB has narrower distribution (10 to ~5000)
    TMDB_PRIOR_C = 6.67   # Catalog mean TMDB vote_average

    @staticmethod
    def _bayesian_shrink(rating: float, votes: Optional[int], m: int, C: float) -> float:
        """Pull a rating toward catalog mean C based on vote-count confidence.
        Falls through unchanged when votes is None (caller did not provide)."""
        if votes is None or votes <= 0:
            return rating
        return (votes / (votes + m)) * rating + (m / (votes + m)) * C

    @classmethod
    def _stretch(cls, raw: float, p05: float, p90: float, p99: float) -> float:
        """Three-segment piecewise linear stretch.
        0..p05 → 0..20 (sub-floor), p05..p90 → 20..90, p90..p99 → 90..98, >p99 → 99."""
        if raw <= 0:
            return 0.0
        if raw < p05:
            return (raw / p05) * cls.STRETCH_FLOOR
        if raw <= p90:
            norm = (raw - p05) / (p90 - p05)
            return cls.STRETCH_FLOOR + norm * (90.0 - cls.STRETCH_FLOOR)
        if raw >= p99:
            return cls.STRETCH_CEIL
        norm = (raw - p90) / (p99 - p90)
        return 90.0 + norm * 8.0

    def calculate_vectorbox_score(
        self,
        omdb_data: Optional[OMDbResponse],
        tmdb_vote_average: float,
        tmdb_vote_count: Optional[int] = None,
        imdb_vote_count: Optional[int] = None,
    ) -> VectorBoxScore:
        """
        Calculates VectorBox score from three sources:
        IMDb (40%), Metacritic (35%), TMDB (25%).
        Rotten Tomatoes excluded — binary consensus metric.

        Pipeline per source:
          1. Bayesian shrinkage (IMDb, TMDB) — pulls low-vote ratings toward
             the catalog mean. Metacritic skipped: it's curated journalism,
             not crowd-sourced, so vote_count doesn't apply.
          2. Two-segment piecewise stretch — p05..p90 → 20..90 (broad),
             p90..p99 → 90..98 (compressed), >p99 → 99 (natural ceiling).
          3. Coverage factor — 1.00 with both crowd sources (IMDb + TMDB),
             0.85 otherwise. Metacritic does not count; see CROWD_SOURCES.

        Vote-count gate: TMDB still requires effective_vote_count >= 10 to
        enter at all. IMDb votes act as a cross-source confidence signal.
        """
        scores = {}
        weights = {}
        raw_scores = {}

        # 1. IMDb — Bayesian shrink + piecewise stretch
        if omdb_data and omdb_data.imdbRating and omdb_data.imdbRating != "N/A":
            try:
                imdb_raw = float(omdb_data.imdbRating)
                raw_scores["imdb"] = imdb_raw
                shrunk = self._bayesian_shrink(
                    imdb_raw, imdb_vote_count, self.IMDB_PRIOR_M, self.IMDB_PRIOR_C
                )
                scores["imdb"] = self._stretch(
                    shrunk, self.IMDB_P05, self.IMDB_P90, self.IMDB_P99
                )
                weights["imdb"] = 0.40
            except (ValueError, TypeError):
                pass

        # 2. TMDB — same pipeline + vote-count gate.
        # F-16 cross-source rescue: thin TMDB pool (<10 votes) is OK if IMDb is robust,
        # but TMDB MUST have at least 1 real vote — otherwise vote_average is a phantom
        # placeholder, not a signal.
        effective_vote_count = max(tmdb_vote_count or 0, imdb_vote_count or 0)
        tmdb_has_enough_votes = effective_vote_count >= 10 and (tmdb_vote_count or 0) >= 1
        if tmdb_vote_average is not None and tmdb_has_enough_votes:
            raw_scores["tmdb"] = tmdb_vote_average
            shrunk = self._bayesian_shrink(
                tmdb_vote_average, tmdb_vote_count, self.TMDB_PRIOR_M, self.TMDB_PRIOR_C
            )
            scores["tmdb"] = self._stretch(
                shrunk, self.TMDB_P05, self.TMDB_P90, self.TMDB_P99
            )
            weights["tmdb"] = 0.25

        # 3. Metacritic — stretch only (no shrinkage; not crowd-sourced)
        if omdb_data and omdb_data.Metascore and omdb_data.Metascore != "N/A":
            try:
                meta_val = int(omdb_data.Metascore)
                raw_scores["meta"] = meta_val
                scores["meta"] = self._stretch(
                    float(meta_val), self.META_P05, self.META_P90, self.META_P99
                )
                weights["meta"] = 0.35
            except (ValueError, TypeError):
                pass

        # 4. Weighted aggregate with proportional redistribution
        total_weight = sum(weights.values())

        breakdown = VectorBoxBreakdown(
            imdb=raw_scores.get("imdb"),
            meta=raw_scores.get("meta"),
            tmdb=raw_scores.get("tmdb"),
        )

        if total_weight == 0:
            return VectorBoxScore(score=None, breakdown=breakdown)

        weighted_avg = sum(
            norm * (weights[src] / total_weight) for src, norm in scores.items()
        )

        # 5. Coverage penalty — a single crowd source can't ride one inflated
        # rating to the top without cross-source validation.
        crowd = sum(1 for src in scores if src in self.CROWD_SOURCES)
        coverage = 1.00 if crowd == len(self.CROWD_SOURCES) else 0.85
        final_score = weighted_avg * coverage

        return VectorBoxScore(score=round(final_score, 1), breakdown=breakdown)

    def score_row(self, movie) -> VectorBoxScore:
        """VBS from the values STORED on the row. Every writer goes through here.

        The refresh paths used to score the LIVE OMDb answer instead, so a failed or
        negative-cached OMDb call dropped the IMDb and Metacritic terms and wrote a
        TMDB-only score (x0.85) over a good one, until the next recalc put it back.
        """
        stored = OMDbResponse(
            Response="True",
            imdbRating=str(movie.imdb_rating) if movie.imdb_rating is not None else None,
            Metascore=str(movie.metacritic_rating) if movie.metacritic_rating is not None else None,
            imdbVotes=str(movie.imdb_vote_count) if movie.imdb_vote_count else None,
        )
        return self.calculate_vectorbox_score(
            stored,
            movie.vote_average,
            tmdb_vote_count=movie.vote_count,
            imdb_vote_count=movie.imdb_vote_count,
        )
