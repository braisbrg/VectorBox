import logging
from types import SimpleNamespace
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from pydantic import BaseModel, confloat, constr
from typing import Optional
from limiter import limiter
from sqlalchemy import select
from sqlalchemy.exc import DataError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.dialects.postgresql import insert
from datetime import datetime, timezone

from config import get_db
from models.database import Movie, UserRating
from dependencies import get_tmdb_client, get_current_user, get_optional_current_user, get_qdrant_service
from services.tmdb_client import TMDBClient, extract_extended_tmdb_metadata, pick_primary_trailer_key
from utils.countries import normalize_country_code
from services.cache_service import consume_ingest_budget
from services.clustering_service import regroup_if_grown
from services.movie_factory import extract_release_dates_map, upcoming_release
from services.movie_service import MovieService
from services.onboarding_service import maybe_complete_onboarding
from services.phrase_words import awards_of
from services.qdrant_service import QdrantService
from models.schemas import TokenResponse

router = APIRouter()
logger = logging.getLogger(__name__)

class RateMovieRequest(BaseModel):
    # None preserves existing fields (e.g. watchlist toggle won't wipe is_liked).
    rating: Optional[confloat(ge=0.5, le=5)] = None
    is_watchlist: Optional[bool] = None
    is_liked: Optional[bool] = None


def web_rating_upsert(user_id: int, movie_id: int, payload: RateMovieRequest):
    """Upsert UserRating from POST /movies/{id}/rate; watch_count=0 marks app-origin rows."""
    clears_reject = (
        payload.rating is not None
        or bool(payload.is_liked)
        or bool(payload.is_watchlist)
    )
    update_fields = {
        'rating': payload.rating if payload.rating is not None else UserRating.rating,
        'is_watchlist': (payload.is_watchlist if payload.is_watchlist is not None
                         else UserRating.is_watchlist),
        'is_liked': payload.is_liked if payload.is_liked is not None else UserRating.is_liked,
        'is_watched': True if payload.rating is not None else UserRating.is_watched,
    }
    if clears_reject:
        update_fields['is_rejected'] = False
    return insert(UserRating).values(
        user_id=user_id,
        movie_id=movie_id,
        rating=payload.rating,
        is_watchlist=bool(payload.is_watchlist),
        is_liked=bool(payload.is_liked),
        is_watched=payload.rating is not None,
        is_rejected=False,
        watched_date=None,  # rating != watch date
        watch_count=0,
        source="app",
        created_at=datetime.now(timezone.utc),
    ).on_conflict_do_update(
        index_elements=['user_id', 'movie_id'],
        set_=update_fields,
    )


async def _user_state(db: AsyncSession, movie_id: int, user_id) -> Optional[dict]:
    """Return user's prior decisions on this movie, or None for anonymous requests."""
    if not user_id:
        return None
    row = (await db.execute(
        select(UserRating.rating, UserRating.is_watched, UserRating.is_watchlist,
               UserRating.is_liked, UserRating.is_rejected, UserRating.review, UserRating.watched_date, UserRating.watch_count)
        .where(UserRating.movie_id == movie_id)
        .where(UserRating.user_id == user_id)
    )).first()
    if not row:
        return {"is_watched": False, "is_watchlist": False, "is_liked": False,
                "is_rejected": False, "rating": None, "review": None, "watched_date": None, "from_app": True}
    return {
        "rating": row.rating,
        "is_watched": bool(row.is_watched),
        "is_watchlist": bool(row.is_watchlist),
        "is_liked": bool(row.is_liked),
        "is_rejected": bool(row.is_rejected),
        "review": row.review,
        "watched_date": row.watched_date.strftime("%Y-%m-%d") if row.watched_date else None,
        "from_app": not row.watch_count,  # A mark made here: Letterboxd's own would come back with the next import.
    }


async def _saga(db: AsyncSession, collection_id: Optional[int]) -> list[dict]:
    """The films of its collection in order, itself included; nothing if we only have this one."""
    if not collection_id:
        return []
    rows = (await db.execute(
        select(Movie.tmdb_id, Movie.title, Movie.title_es, Movie.year, Movie.poster_path, Movie.vectorbox_score)
        .where(Movie.collection_id == collection_id, Movie.is_excluded.is_(False), Movie.is_adult.is_(False))
        .order_by(Movie.year.asc().nullslast(), Movie.release_date_ww.asc().nullslast(), Movie.tmdb_id)
    )).all()
    return [dict(r._mapping) for r in rows] if len(rows) > 1 else []


def _serialize_movie_detail(
    tmdb_id: int, *, title: Optional[str], year: Optional[int], runtime: Optional[int],
    genres: list, overview: str, poster_url: Optional[str], backdrop_path: Optional[str],
    directors: list, cast: list, tagline: Optional[str], title_es: Optional[str],
    overview_es: Optional[str], vote_average: Optional[float], vote_count: Optional[int],
    vectorbox_score: Optional[float] = None, imdb_rating: Optional[float] = None,
    metacritic_rating: Optional[float] = None, imdb_vote_count: Optional[int] = None,
    letterboxd_rating: Optional[float] = None, letterboxd_vote_count: Optional[int] = None,
    production_companies: list | None = None, writers: list | None = None,
    composers: list | None = None, cinematographers: list | None = None,
    budget: Optional[int] = None, revenue: Optional[int] = None,
    videos: list | None = None,
    streaming_providers: list | None = None, user_state: Optional[dict] = None,
    release: Optional[dict] = None, original_title: Optional[str] = None, tagline_es: Optional[str] = None,
    countries: list | None = None, oscar_wins: Optional[int] = None, saga: list | None = None,
) -> dict:
    curated_videos = videos or []
    return {
        "tmdb_id": tmdb_id,
        "title": title,
        "year": year,
        "runtime": runtime,
        "genres": genres,
        "overview": overview,
        "poster_url": poster_url,
        "backdrop_path": backdrop_path,
        "directors": directors,
        "cast": cast,
        "production_companies": production_companies or [],
        "writers": writers or [],
        "composers": composers or [],
        "cinematographers": cinematographers or [],
        "budget": budget,
        "revenue": revenue,
        "videos": curated_videos,
        "trailer_key": pick_primary_trailer_key(curated_videos),
        "tagline": tagline,
        "match_score": None,
        "vectorbox_score": vectorbox_score,
        "imdb_rating": imdb_rating,
        "metacritic_rating": metacritic_rating,
        "vote_average": vote_average,
        "vote_count": vote_count,
        "imdb_vote_count": imdb_vote_count,
        "letterboxd_rating": letterboxd_rating,
        "letterboxd_vote_count": letterboxd_vote_count,
        "title_es": title_es,
        "overview_es": overview_es,
        "streaming_providers": streaming_providers,
        "user_state": user_state,
        "release": release,
        "original_title": original_title,
        "tagline_es": tagline_es,
        "countries": countries or [],
        "oscar_wins": oscar_wins or 0,
        "awards": awards_of(tmdb_id),
        "saga": saga or [],
    }


@router.get("/{tmdb_id}")
@limiter.limit("60/minute")
async def get_movie_details(
    # Public guest dossier; rate limit bounds enumerable TMDB/provider calls.
    request: Request,
    tmdb_id: int,
    country: constr(min_length=2, max_length=2, pattern=r"^[A-Za-z]{2}$") = "ES",
    db: AsyncSession = Depends(get_db),
    tmdb: TMDBClient = Depends(get_tmdb_client),
    current_user: Optional[TokenResponse] = Depends(get_optional_current_user),
):
    """Fetch complete movie metadata by TMDB ID, prioritizing local DB."""
    try:
        country = normalize_country_code(country)
        movie = (await db.execute(select(Movie).where(Movie.tmdb_id == tmdb_id))).scalars().first()
        if movie:
            streaming_providers: list[str] | None = None
            try:
                from services.provider_service import ProviderService, provider_names
                found = await ProviderService(db, tmdb).get_providers(movie.id, country)
                streaming_providers = None if found is None else provider_names(found)
            except Exception:
                logger.warning(f"Provider lookup failed for movie {tmdb_id}", exc_info=True)
            return _serialize_movie_detail(
                movie.tmdb_id,
                title=movie.title, year=movie.year, runtime=movie.runtime,
                genres=movie.genres or [], overview=movie.overview,
                poster_url=movie.poster_path, backdrop_path=movie.backdrop_path,
                directors=movie.directors or [], cast=movie.cast or [], tagline=movie.tagline,
                title_es=movie.title_es, overview_es=movie.overview_es,
                vote_average=movie.vote_average, vote_count=movie.vote_count,
                vectorbox_score=movie.vectorbox_score, imdb_rating=movie.imdb_rating,
                metacritic_rating=movie.metacritic_rating, imdb_vote_count=movie.imdb_vote_count,
                letterboxd_rating=movie.letterboxd_rating, letterboxd_vote_count=movie.letterboxd_vote_count,
                production_companies=movie.production_companies or [],
                writers=movie.writers or [], composers=movie.composers or [],
                cinematographers=movie.cinematographers or [],
                budget=movie.budget, revenue=movie.revenue, videos=movie.videos or [],
                streaming_providers=streaming_providers,
                release=upcoming_release(movie, country),
                original_title=movie.original_title, tagline_es=movie.tagline_es,
                countries=movie.omdb_countries, oscar_wins=movie.oscar_wins,
                saga=await _saga(db, movie.collection_id),
                user_state=await _user_state(db, movie.id, current_user.user_id if current_user else None),
            )

        logger.info(f"Movie {tmdb_id} not in local DB. Fetching from TMDB.")
        details = await tmdb.get_movie_details(tmdb_id)
        if not details:
            raise HTTPException(status_code=404, detail="Movie not found in external provider.")

        ext = extract_extended_tmdb_metadata(details)
        return _serialize_movie_detail(
            tmdb_id,
            title=details.get("title"),
            year=int(details["release_date"][:4]) if details.get("release_date") else None,
            runtime=details.get("runtime"),
            genres=[g["name"] for g in details.get("genres", [])],
            overview=details.get("overview", ""),
            poster_url=details.get("poster_path"), backdrop_path=details.get("backdrop_path"),
            directors=details.get("directors") or [], cast=ext["cast"] or details.get("cast") or [],
            production_companies=ext["production_companies"],
            writers=ext["writers"], composers=ext["composers"],
            cinematographers=ext["cinematographers"],
            budget=ext["budget"], revenue=ext["revenue"], videos=ext["videos"],
            tagline=details.get("tagline"), title_es=details.get("title_es"),
            overview_es=details.get("overview_es"),
            original_title=details.get("original_title"), tagline_es=details.get("tagline_es"),
            vote_average=details.get("vote_average"), vote_count=details.get("vote_count"),
            release=upcoming_release(SimpleNamespace(
                release_dates=extract_release_dates_map(details), is_upcoming=details.get("status") not in (None, "Released"),
            ), country),
        )
    except (HTTPException, DataError):
        raise
    except Exception as e:
        logger.error(f"Failed to fetch movie details for {tmdb_id}: {e}")
        raise HTTPException(status_code=500, detail="Internal Server Error")


@router.post("/{tmdb_id}/rate")
@limiter.limit("60/minute")
async def rate_movie(
    request: Request,
    tmdb_id: int,
    payload: RateMovieRequest,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    current_user: TokenResponse = Depends(get_current_user),
    tmdb: TMDBClient = Depends(get_tmdb_client),
    qdrant: QdrantService = Depends(get_qdrant_service),
):
    """Rate a movie, add to watchlist, or like it."""
    movie_service = MovieService(db, tmdb=tmdb)
    try:
        existing_movie = (await db.execute(select(Movie).where(Movie.tmdb_id == tmdb_id))).scalars().first()
        if existing_movie is not None:
            movie = existing_movie
        else:
            if not await consume_ingest_budget(current_user.user_id, count=1):
                raise HTTPException(
                    status_code=429,
                    detail="Hourly new-movie ingestion limit reached. Try again later.",
                )
            movie = await movie_service.get_or_create_movie(tmdb_id)
        if not movie:
            raise HTTPException(status_code=404, detail="Movie not found in TMDB.")

        await db.execute(web_rating_upsert(current_user.user_id, movie.id, payload))
        await db.commit()
        await maybe_complete_onboarding(current_user.user_id, db)
        from services.cache_service import invalidate_user_cache
        await invalidate_user_cache(current_user.user_id)
        background_tasks.add_task(regroup_if_grown, current_user.user_id, qdrant)

        return {"status": "success", "message": "Rating updated."}

    except (HTTPException, DataError):
        raise
    except Exception as e:
        logger.error(f"Failed to rate movie {tmdb_id}: {e}")
        await db.rollback()
        raise HTTPException(status_code=500, detail="Failed to update rating")
    finally:
        await movie_service.close()
