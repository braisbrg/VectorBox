"""Does each row hold what its title says? Executed on Postgres, because the rules live in SQL.

Measured 2026-12-24 on seven accounts:
  - Releases read only `is_upcoming`, which just the seed script sets: 61 films with a Spanish date ahead of them
    (the next Jumanji, Zelda, Starfighter) could never appear.
  - Hidden Gems capped IMDb votes only: Wings of Desire (85k there, 211k on Letterboxd) was in six of the seven.
  - The themed row chose by genre alone. "Based on True Crime" held two or three real cases out of twenty,
    "Comfort Watch" held Mary and Max, and "Subtitles Required" gave a Spanish reader a film in Spanish.

Everything happens in one transaction that is rolled back. One test function on purpose: the engine's pool
belongs to the first event loop.
"""
from datetime import date, timedelta
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import select


@pytest.mark.integration
@pytest.mark.asyncio
async def test_each_row_holds_what_its_title_says():
    from config import AsyncSessionLocal, engine as db_engine
    from models.database import Movie, User
    from services import recommendation_engine as rec

    rows = {}

    async def hydrate(_engine, movies, *_a, **_k):
        rows["films"] = list(movies)
        return []

    qdrant = AsyncMock(get_vectors_batch=AsyncMock(return_value={}), search_similar=AsyncMock(return_value=[]))
    eng = rec.RecommendationEngine(qdrant=qdrant, embedding_service=None)
    async with AsyncSessionLocal() as s:
        try:
            user = User(username="it-feed-rows")
            film = Movie(tmdb_id=2_000_000_001, title="Imported with a watchlist", year=date.today().year, genres=["Drama"],
                         popularity=1e6, is_upcoming=False, release_date_es=date.today() + timedelta(days=30))
            s.add_all([user, film])
            await s.flush()
            with patch.object(rec, "hydrate_feed_items", hydrate), patch.object(rec, "get_shared_redis", side_effect=OSError):
                await eng.get_upcoming_section(user.id, s, AsyncMock(), set(), "ES", genre_preferences=[])
                assert film.tmdb_id in [m.tmdb_id for m in rows["films"]]

                gems = (await s.execute(select(Movie).where(*rec.hidden_gem_clauses(rec._SIGNAL_C_RICH)))).scalars().all()
                assert gems and max(m.letterboxd_vote_count or 0 for m in gems) <= rec.SIGNAL_C_MAX_VOTES

                themed = {}
                for i, theme in enumerate(rec.GLOBAL_THEMES):
                    with patch.object(rec.random, "randint", return_value=i), patch.object(rec.random, "uniform", return_value=1.0):
                        await eng.get_niche_picks_section(user.id, s, AsyncMock(), set(), "FR")
                    themed[theme["id"]] = rows["films"]
                assert {k: len(v) for k, v in themed.items() if len(v) < 20} == {}
                assert not {m.original_language for m in themed["subtitles_required"]} & {"en", "fr"}
                assert all(set(m.keywords) & {"true crime", "based on true story", "based on real person"} for m in themed["based_on_true_crime"])
                assert all(m.mood_gravedad <= 40 and m.mood_humanidad >= 70 for m in themed["comfort_watch"])
        finally:
            await s.rollback()
    await db_engine.dispose()
