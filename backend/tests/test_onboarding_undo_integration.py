"""Undoing a carousel rating removes it from the server (found 2026-11-21).

The carousel's undo only moved the card back on screen: the POST had already saved the
row, and nothing took it away. A guest who tapped "loved it" by mistake, undid, and then
chose "haven't seen" kept a watched 5★ like on a film never seen: it fed the clusters,
hid the film from recommendations and travelled to the account on signing in. Re-rating
did not clean it either, because the upsert ORs `is_liked`.

Undo now deletes the row, but only one the carousel wrote (`watch_count = 0`): a film
that came from Letterboxd is never removed by an undo.

`integration`: it runs the DELETE on Postgres inside one transaction that is rolled back.
"""
import uuid

import pytest
from sqlalchemy import select


@pytest.mark.integration
@pytest.mark.asyncio
async def test_undo_removes_the_carousel_row_and_never_an_imported_one():
    from config import AsyncSessionLocal, engine
    from models.database import Movie, User, UserRating
    from routers.onboarding import remove_carousel_rating

    try:
        async with AsyncSessionLocal() as s:
            try:
                guest = User(username=f"it-undo-{uuid.uuid4().hex[:12]}", is_anonymous=True,
                             onboarding_completed=True)
                s.add(guest)
                await s.flush()
                (carousel_id, carousel_tmdb), (imported_id, imported_tmdb) = (await s.execute(
                    select(Movie.id, Movie.tmdb_id).order_by(Movie.id).limit(2))).all()
                s.add_all([
                    UserRating(user_id=guest.id, movie_id=carousel_id, rating=5.0, watch_count=0,
                               is_watched=True, is_liked=True, is_watchlist=False, is_rejected=False),
                    UserRating(user_id=guest.id, movie_id=imported_id, rating=4.0, watch_count=1,
                               is_watched=True, is_liked=False, is_watchlist=False, is_rejected=False),
                ])
                await s.flush()

                after_carousel = await remove_carousel_rating(s, guest.id, carousel_tmdb)
                after_imported = await remove_carousel_rating(s, guest.id, imported_tmdb)

                left = (await s.execute(
                    select(UserRating.movie_id).where(UserRating.user_id == guest.id))).scalars().all()
                assert left == [imported_id]
                assert (after_carousel, after_imported) == (1, 1)
                assert guest.onboarding_ratings_count == 1
                assert guest.onboarding_completed is True  # an undo never reopens onboarding
            finally:
                await s.rollback()
    finally:
        await engine.dispose()
