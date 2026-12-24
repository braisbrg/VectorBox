"""The carousel's search finds a film typed without accents, or by its Spanish title
(found 2026-11-22).

`GET /onboarding/search` was `title ILIKE %q%`: "Amelie" found nothing (the film is
"Amélie"), and a guest using the Spanish interface who typed "El viaje de Chihiro" got
no Spirited Away, because `title_es` was never searched. It now folds accents and
punctuation the way the autocomplete does, over title, title_es and original_title.

`integration`: the fold is `unaccent()` in Postgres. The two probe films are taken from
the live catalogue (the most-voted accented title, and the most-voted film whose Spanish
title differs), so the test does not hard-code what the catalogue holds.
"""
import pytest
from sqlalchemy import desc, select
from starlette.requests import Request


@pytest.mark.integration
@pytest.mark.asyncio
async def test_carousel_search_folds_accents_and_reads_the_spanish_title():
    from config import AsyncSessionLocal, engine
    from models.database import Movie
    from routers.onboarding import search_onboarding_movies
    from services.phrase_lexicon import normalize_needle

    searchable = (Movie.poster_path.isnot(None), Movie.vectorbox_score.isnot(None))
    request = Request({"type": "http", "method": "GET", "path": "/", "headers": []})
    try:
        async with AsyncSessionLocal() as s:
            accented = (await s.execute(
                select(Movie).where(Movie.title.op("~")("[À-ÿ]"), *searchable)
                .order_by(desc(Movie.vote_count)).limit(1))).scalar_one()
            spanish = (await s.execute(
                select(Movie).where(Movie.title_es.isnot(None), Movie.title_es != Movie.title,
                                    *searchable)
                .order_by(desc(Movie.vote_count)).limit(1))).scalar_one()

            plain = await search_onboarding_movies.__wrapped__(
                request=request, q=normalize_needle(accented.title), db=s)
            by_spanish = await search_onboarding_movies.__wrapped__(
                request=request, q=spanish.title_es, db=s)

        assert accented.tmdb_id in [m["tmdb_id"] for m in plain], accented.title
        assert spanish.tmdb_id in [m["tmdb_id"] for m in by_spanish], spanish.title_es
    finally:
        await engine.dispose()
