"""Release notices carry data, not sentences.

2026-12-22: the engine sent `release_badge` / `release_note` already written in English ("OUT · NO ES DATE",
"5 days left · 27 Dec"), so the Spanish interface showed them as they came.
2026-12-23: a film with only its US date was labelled "WW" (worldwide), a release that does not exist.
"""
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from services.movie_factory import upcoming_release
from services.recommendation_engine import RecommendationEngine

SOON, PAST = date.today() + timedelta(days=5), date.today() - timedelta(days=5)


@pytest.mark.asyncio
@pytest.mark.parametrize("es, us, others, region, day, out_in", [
    (SOON, None, {}, "ES", SOON, None),
    (SOON, PAST, {}, "ES", SOON, "US"),
    (None, SOON, {}, "US", SOON, None),
    (None, PAST, {}, "ES", None, "US"),
    (None, None, {}, None, None, None),
    # 22 of the 62 upcoming films were dated only in a third country and read "it has no release date yet".
    (None, None, {"FR": SOON.isoformat()}, "FR", SOON, None),
    (SOON, None, {"JP": PAST.isoformat()}, "ES", SOON, "JP"),
    (SOON, PAST, {"CA": (PAST - timedelta(days=60)).isoformat()}, "ES", SOON, "US"),
])
async def test_an_upcoming_film_says_where_and_when_as_data(es, us, others, region, day, out_in):
    film = SimpleNamespace(id=1, tmdb_id=10, release_date_es=es, release_date_us=us, release_date_ww=None, release_dates=others, is_upcoming=True)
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
        "type": "upcoming", "region": region, "out_in": out_in,
        "release_date": day.isoformat() if day else None,
    }]


def test_a_released_film_announces_nothing():
    """Every card and the film page ask this, so an old film without a Spanish date must stay quiet."""
    film = lambda es, us: SimpleNamespace(release_date_es=es, release_date_us=us, release_dates=None, is_upcoming=False)
    assert upcoming_release(film(None, PAST), "ES") is None
    assert upcoming_release(film(PAST, SOON), "ES") is None
    assert upcoming_release(film(SOON, PAST), "ES")["out_in"] == "US"
    # 16 films already out abroad, some with a Q over 80, were announced by their American date and could not be marked as seen.
    assert upcoming_release(film(None, SOON), "ES") is None
