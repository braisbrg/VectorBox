"""Shared UserRating/Movie query and FeedItem hydration helpers."""
from typing import Callable, Iterable, Optional, Set
from fastapi import HTTPException
from sqlalchemy import ARRAY, Integer, all_, literal, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Bundle

from models.database import Movie, User, UserRating
from models.schemas import FeedItem
from services.provider_service import provider_names


def library_rows(*movie_cols):
    """SELECT of (ur, movie) as plain rows, for queries that read a user's whole library.

    ORM instances were most of the CPU of a cold feed: 16,758 per request (2026-12-22).
    """
    return select(
        Bundle("ur", UserRating.rating, UserRating.is_liked, UserRating.watched_date, UserRating.watch_count),
        Bundle("movie", *movie_cols),
    ).join_from(UserRating, Movie, UserRating.movie_id == Movie.id)


def id_not_in(column, ids: Iterable[int]):
    """`column` NOT IN `ids` as one array parameter: a library is thousands of ids, repeated per row."""
    return column != all_(literal(list(ids), ARRAY(Integer)))


async def get_movie_by_tmdb_or_404(db: AsyncSession, tmdb_id: int, detail: str = "Movie not found") -> Movie:
    """Fetch a Movie by TMDB ID or raise HTTP 404."""
    movie = (await db.execute(select(Movie).where(Movie.tmdb_id == tmdb_id))).scalar_one_or_none()
    if not movie:
        raise HTTPException(status_code=404, detail=detail)
    return movie


async def get_user_or_404(db: AsyncSession, user_id: int) -> User:
    """Fetch a User by ID or raise HTTP 404."""
    user = (await db.execute(select(User).where(User.id == user_id))).scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    return user


async def get_rated_tmdb_ids(db: AsyncSession, user_id: int) -> Set[int]:
    """TMDB ID set of all films present in `user_id`'s UserRating rows."""
    rows = await db.execute(
        select(Movie.tmdb_id)
        .join(UserRating, UserRating.movie_id == Movie.id)
        .where(UserRating.user_id == user_id)
    )
    return set(rows.scalars().all())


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


async def get_excluded_id_sets(db: AsyncSession, user_id: int) -> tuple[Set[int], Set[int]]:
    """Fetch both internal `Movie.id` and `Movie.tmdb_id` excluded sets in one query."""
    rows = (
        await db.execute(
            select(UserRating.movie_id, Movie.tmdb_id)
            .join(Movie, UserRating.movie_id == Movie.id)
            .where(UserRating.user_id == user_id)
            .where(or_(UserRating.is_watched.is_(True), UserRating.is_rejected.is_(True)))
        )
    ).all()
    movie_ids = {mid for mid, _ in rows if mid is not None}
    tmdb_ids = {tid for _, tid in rows if tid is not None}
    return movie_ids, tmdb_ids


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
        prov_names = provider_names(providers_map.get(movie.id))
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
