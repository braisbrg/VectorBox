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
def test_an_upcoming_film_says_where_and_when_as_data(es, us, others, region, day, out_in):
    film = SimpleNamespace(release_date_es=es, release_date_us=us, release_dates=others, is_upcoming=True)
    assert upcoming_release(film, "ES") == {
        "type": "upcoming", "region": region, "out_in": out_in,
        "release_date": day.isoformat() if day else None,
    }


@pytest.mark.asyncio
async def test_the_releases_row_keeps_what_the_reader_waits_for():
    """2026-12-24: undated films and films dated only in Japan filled the row, and all seven accounts opened with the same three."""
    day = lambda n: date.today() + timedelta(days=n)
    film = lambda i, es=None, us=None, others=None: SimpleNamespace(
        id=i, tmdb_id=i, release_date_es=es, release_date_us=us, release_dates=others or {}, is_upcoming=True)
    # As the query returns them: by popularity, with what must not appear on top.
    popular = [film(i, es=day(100 - i)) for i in range(1, 21)]
    saved, alike = film(50, es=day(3)), film(51, es=day(4))
    noise = [film(60), film(61, others={"JP": day(9).isoformat()}), film(62, es=day(400)), film(63, us=day(2))]
    db = AsyncMock()
    db.execute = AsyncMock(return_value=MagicMock(**{"scalars.return_value.all.return_value": [*noise, *popular, alike, saved]}))
    chosen = []

    async def hydrate(_engine, movies, *_a, contributors_fn, **_k):
        chosen.extend((m.tmdb_id, contributors_fn(m)[0]["region"]) for m in movies)
        return []

    engine = RecommendationEngine.__new__(RecommendationEngine)
    engine._likeness_to_favorites = AsyncMock(return_value={51: 0.9, 1: 0.8, 20: 0.2})
    with patch("services.recommendation_engine.hydrate_feed_items", hydrate), \
         patch("services.recommendation_engine.get_watchlist_tmdb_ids", AsyncMock(return_value=[50])):
        await engine.get_upcoming_section(1, db, AsyncMock(), set(), "ES", genre_preferences=[])

    ids = [i for i, _ in chosen]
    assert len(ids) == 15 and {50, 51, 1} <= set(ids)
    assert ids[:2] == [50, 51]  # by date
    assert not {60, 61, 62, 63} & set(ids)  # a US date only fills a short row
    assert {r for _, r in chosen} == {"ES"}


def test_a_released_film_announces_nothing():
    """Every card and the film page ask this, so an old film without a Spanish date must stay quiet."""
    film = lambda es, us: SimpleNamespace(release_date_es=es, release_date_us=us, release_dates=None, is_upcoming=False)
    assert upcoming_release(film(None, PAST), "ES") is None
    assert upcoming_release(film(PAST, SOON), "ES") is None
    assert upcoming_release(film(SOON, PAST), "ES")["out_in"] == "US"
    # 16 films already out abroad, some with a Q over 80, were announced by their American date and could not be marked as seen.
    assert upcoming_release(film(None, SOON), "ES") is None
