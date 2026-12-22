"""Hermetic tests for MDBListClient parsing, scale normalization, and quota/error safety."""
import logging
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from services.mdblist_client import MDBListClient, extract_letterboxd_rating, extract_tmdb_id


def test_extract_letterboxd_rating_single_and_batch_scales():
    get_payload = {
        "ids": {"tmdb": 496243},
        "ratings": [{"source": "letterboxd", "value": 4.5, "score": 90, "votes": 6096639}],
    }
    post_payload = {
        "ids": {"tmdb": 496243},
        "ratings": [{"source": "letterboxd", "value": 9.0, "score": 90, "votes": 6096639}],
    }
    low_post_payload = {
        "ids": {"tmdb": 999},
        "ratings": [{"source": "letterboxd", "value": 4.8, "score": 48, "votes": 1200}],
    }

    assert extract_tmdb_id(get_payload) == 496243
    assert extract_letterboxd_rating(get_payload) == (4.5, 6096639)
    assert extract_letterboxd_rating(post_payload) == (4.5, 6096639)
    assert extract_letterboxd_rating(low_post_payload) == (2.4, 1200)


def test_extract_letterboxd_rating_handles_missing_and_invalid_fields():
    assert extract_letterboxd_rating({"ratings": [{"source": "imdb", "value": 8.0}]}) == (None, None)
    assert extract_letterboxd_rating(
        {"ratings": [{"source": "letterboxd", "value": "n/a", "votes": None}]}
    ) == (None, None)
    assert extract_letterboxd_rating({"ratings": "not-a-list"}) == (None, None)


@pytest.mark.asyncio
async def test_fetch_movies_batch_parses_items_and_stops_on_429_without_key_leak(caplog):
    secret = "super_secret_mdblist_key_123"
    ok_resp = httpx.Response(
        200,
        headers={"x-ratelimit-limit": "1000", "x-ratelimit-remaining": "997"},
        json=[
            {
                "ids": {"tmdb": 129},
                "ratings": [{"source": "letterboxd", "value": 8.8, "score": 88, "votes": 4204002}],
            }
        ],
    )
    rate_resp = httpx.Response(
        429,
        headers={"x-ratelimit-limit": "1000", "x-ratelimit-remaining": "0"},
        json={"error": "rate limit"},
    )

    mock_http = MagicMock(spec=httpx.AsyncClient)
    mock_http.post = AsyncMock(return_value=ok_resp)
    client = MDBListClient(api_key=secret, client=mock_http)

    parsed, quota = await client.fetch_movies_batch([129])
    assert parsed == {129: {"tmdb_id": 129, "letterboxd_rating": 4.4, "letterboxd_vote_count": 4204002}}
    assert quota == {"limit": 1000, "remaining": 997, "status_code": 200}

    with caplog.at_level(logging.WARNING):
        mock_http.post = AsyncMock(return_value=rate_resp)
        parsed_429, quota_429 = await client.fetch_movies_batch([129])
    assert parsed_429 == {}
    assert quota_429["status_code"] == 429
    assert secret not in caplog.text
