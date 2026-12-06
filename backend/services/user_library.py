"""Shared UserRating/Movie query and FeedItem hydration helpers."""
from typing import Callable, Iterable, Optional, Set
from fastapi import HTTPException
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from models.database import Movie, UserRating
from models.schemas import FeedItem


async def get_movie_by_tmdb_or_404(db: AsyncSession, tmdb_id: int) -> Movie:
    """Fetch a Movie by TMDB ID or raise HTTP 404."""
    movie = (await db.execute(select(Movie).where(Movie.tmdb_id == tmdb_id))).scalar_one_or_none()
    if not movie:
        raise HTTPException(status_code=404, detail="Movie not found")
    return movie


async def get_excluded_movie_ids(db: AsyncSession, user_id: int) -> Set[int]:
    """Internal Movie.id set of films watched or rejected by `user_id`."""
    rows = await db.execute(
        select(UserRating.movie_id)
        .where(UserRating.user_id == user_id)
        .where(or_(UserRating.is_watched.is_(True), UserRating.is_rejected.is_(True)))
    )
    return set(rows.scalars().all())


async def get_excluded_tmdb_ids(db: AsyncSession, user_id: int) -> Set[int]:
    """TMDB ID set of films watched or rejected by `user_id`."""
    rows = await db.execute(
        select(Movie.tmdb_id)
        .join(UserRating, UserRating.movie_id == Movie.id)
        .where(UserRating.user_id == user_id)
        .where(or_(UserRating.is_watched.is_(True), UserRating.is_rejected.is_(True)))
    )
    return set(rows.scalars().all())


async def get_watched_tmdb_ids(db: AsyncSession, user_id: int) -> Set[int]:
    """TMDB ID set of films watched by `user_id`."""
    rows = await db.execute(
        select(Movie.tmdb_id)
        .join(UserRating, UserRating.movie_id == Movie.id)
        .where(UserRating.user_id == user_id, UserRating.is_watched.is_(True))
    )
    return set(rows.scalars().all())


async def get_watchlist_tmdb_ids(db: AsyncSession, user_id: int) -> list[int]:
    """TMDB IDs on `user_id`'s watchlist that are still unwatched."""
    rows = await db.execute(
        select(Movie.tmdb_id)
        .join(UserRating, UserRating.movie_id == Movie.id)
        .where(
            UserRating.user_id == user_id,
            UserRating.is_watchlist.is_(True),
            UserRating.is_watched.is_(False),
        )
    )
    return list(rows.scalars().all())


async def hydrate_feed_items(
    engine,
    movies: Iterable[Movie],
    country: str,
    tmdb,
    *,
    provider_service=None,
    providers_map: Optional[dict] = None,
    contributors_fn: Optional[Callable[[Movie], Optional[list[dict]]]] = None,
    score_fn: Optional[Callable[[Movie], Optional[float]]] = None,
    seen_ids: Optional[Set[int]] = None,
) -> list[FeedItem]:
    """Batch-fetch providers and build FeedItem objects via `engine.create_feed_item`."""
    movie_list = list(movies)
    if not movie_list:
        return []
    if providers_map is None:
        providers_map = (
            await provider_service.get_providers_batch([m.id for m in movie_list], country)
            if provider_service
            else {}
        )
    items: list[FeedItem] = []
    for movie in movie_list:
        prov_names = [p["provider_name"] for p in providers_map.get(movie.id, [])]
        item = await engine.create_feed_item(
            movie,
            score_fn(movie) if score_fn else None,
            country,
            tmdb,
            contributors=contributors_fn(movie) if contributors_fn else None,
            provider_service=provider_service,
            streaming_providers=prov_names,
        )
        items.append(item)
        if seen_ids is not None:
            seen_ids.add(movie.tmdb_id)
    return items
