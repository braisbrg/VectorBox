"""Async MDBList API v2 client for fetching Letterboxd ratings and vote counts."""
import logging
import os
from typing import Any, Dict, List, Optional, Tuple
import httpx

logger = logging.getLogger(__name__)


def _parse_int_header(headers: httpx.Headers, name: str) -> Optional[int]:
    raw = headers.get(name)
    if raw is None:
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def extract_letterboxd_rating(payload: Dict[str, Any]) -> Tuple[Optional[float], Optional[int]]:
    """Extract (rating_0_to_5, votes) for source=='letterboxd' from an MDBList item.

    MDBList returns Letterboxd `value` on a 0..5 scale in single-GET responses,
    but on a 0..10 scale in batch POST responses (where `score` is always 0..100).
    Disambiguating against `score` (and `value > 5.0`) keeps stored values strictly on 0..5.
    """
    if not isinstance(payload, dict):
        return None, None
    ratings = payload.get("ratings")
    if not isinstance(ratings, list):
        return None, None

    for entry in ratings:
        if not isinstance(entry, dict) or entry.get("source") != "letterboxd":
            continue

        raw_val = entry.get("value")
        raw_score = entry.get("score")
        raw_votes = entry.get("votes")

        rating_5: Optional[float] = None
        if raw_val is not None:
            try:
                val = float(raw_val)
                if val > 0:
                    score_num: Optional[float] = None
                    if raw_score is not None:
                        try:
                            score_num = float(raw_score)
                        except (TypeError, ValueError):
                            score_num = None
                    # POST /tmdb/movie returns Letterboxd on 0..10 (e.g. value=9.0, score=90),
                    # whereas GET returns 0..5 (e.g. value=4.5, score=90).
                    if val > 5.0 or (
                        score_num is not None
                        and score_num > 0
                        and abs(val * 10.0 - score_num) < abs(val * 20.0 - score_num)
                    ):
                        val = val / 2.0
                    rating_5 = round(min(5.0, max(0.0, val)), 2)
            except (TypeError, ValueError):
                rating_5 = None

        votes: Optional[int] = None
        if raw_votes is not None:
            try:
                parsed_votes = int(raw_votes)
                if parsed_votes >= 0:
                    votes = parsed_votes
            except (TypeError, ValueError):
                votes = None

        return rating_5, votes

    return None, None


def extract_tmdb_id(payload: Dict[str, Any]) -> Optional[int]:
    """Extract TMDB integer ID from an MDBList response item."""
    if not isinstance(payload, dict):
        return None
    ids = payload.get("ids")
    if isinstance(ids, dict) and ids.get("tmdb") is not None:
        try:
            return int(ids["tmdb"])
        except (TypeError, ValueError):
            return None
    return None


class MDBListClient:
    """Thin async client for MDBList batch lookups (`POST /tmdb/movie`)."""

    BASE_URL = "https://api.mdblist.com"
    MAX_BATCH_SIZE = 100

    def __init__(self, api_key: Optional[str] = None, client: Optional[httpx.AsyncClient] = None):
        self.api_key = (api_key if api_key is not None else os.getenv("MDBLIST_API_KEY", "")).strip()
        self._external_client = client
        self.client = client if client else httpx.AsyncClient(timeout=20.0)

    async def close(self) -> None:
        if not self._external_client:
            await self.client.aclose()

    async def aclose(self) -> None:
        await self.close()

    async def fetch_movies_batch(
        self, tmdb_ids: List[int]
    ) -> Tuple[Dict[int, Dict[str, Any]], Dict[str, Optional[int]]]:
        """Fetch MDBList metadata for up to 100 TMDB movie IDs in one POST request.

        Returns `(results_by_tmdb_id, quota_info)`. Stops cleanly on HTTP 429 without retry.
        """
        quota: Dict[str, Optional[int]] = {"limit": None, "remaining": None, "status_code": None}
        if not self.api_key or not tmdb_ids:
            return {}, quota

        batch = [int(tid) for tid in tmdb_ids[: self.MAX_BATCH_SIZE]]
        try:
            response = await self.client.post(
                f"{self.BASE_URL}/tmdb/movie",
                params={"apikey": self.api_key},
                json={"ids": batch},
            )
        except Exception as exc:
            # Never log raw request URLs containing apikey query params.
            logger.warning("MDBList request failed (%s)", type(exc).__name__)
            return {}, quota

        quota = {
            "limit": _parse_int_header(response.headers, "x-ratelimit-limit"),
            "remaining": _parse_int_header(response.headers, "x-ratelimit-remaining"),
            "status_code": response.status_code,
        }

        if response.status_code == 429:
            logger.warning("MDBList rate limit reached (HTTP 429).")
            return {}, quota
        if response.status_code != 200:
            logger.warning("MDBList HTTP %s on /tmdb/movie batch (%d ids)", response.status_code, len(batch))
            return {}, quota

        try:
            body = response.json()
        except Exception:
            logger.warning("MDBList returned non-JSON payload (HTTP %s)", response.status_code)
            return {}, quota

        items = body if isinstance(body, list) else ([body] if isinstance(body, dict) else [])
        parsed: Dict[int, Dict[str, Any]] = {}
        for item in items:
            tid = extract_tmdb_id(item)
            if tid is None:
                continue
            lb_rating, lb_votes = extract_letterboxd_rating(item)
            parsed[tid] = {
                "tmdb_id": tid,
                "letterboxd_rating": lb_rating,
                "letterboxd_vote_count": lb_votes,
            }
        return parsed, quota
