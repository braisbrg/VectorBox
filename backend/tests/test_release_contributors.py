"""Release notices carry data, not sentences.

2026-12-22: the engine sent `release_badge` / `release_note` already written in English ("OUT · NO ES DATE",
"5 days left · 27 Dec"), so the Spanish interface showed them as they came.
"""
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from services.recommendation_engine import RecommendationEngine

SOON, PAST = date.today() + timedelta(days=5), date.today() - timedelta(days=5)


@pytest.mark.asyncio
@pytest.mark.parametrize("es, us, region, day, original_out", [
    (SOON, None, "ES", SOON, False),
    (SOON, PAST, "ES", SOON, True),
    (None, SOON, "WW", SOON, False),
    (None, PAST, "ES", None, True),
    (None, None, None, None, False),
])
async def test_an_upcoming_film_says_where_and_when_as_data(es, us, region, day, original_out):
    film = SimpleNamespace(id=1, tmdb_id=10, release_date_es=es, release_date_us=us, release_date_ww=None)
    db = AsyncMock()
    db.execute = AsyncMock(return_value=MagicMock(**{"scalars.return_value.all.return_value": [film]}))
    seen = []

    async def hydrate(_engine, movies, *_a, contributors_fn, **_k):
        seen.extend(contributors_fn(m)[0] for m in movies)
        return []

    engine = RecommendationEngine.__new__(RecommendationEngine)
    with patch("services.recommendation_engine.hydrate_feed_items", hydrate):
        await engine.get_upcoming_section(1, db, AsyncMock(), set(), "ES", user_center_vector=None, genre_preferences=[])

    assert seen == [{
        "type": "upcoming", "region": region, "original_out": original_out,
        "release_date": day.isoformat() if day else None,
    }]
