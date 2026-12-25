"""Refresh movie metadata from TMDB/OMDb and sync availability & Qdrant payloads."""
import argparse
import asyncio
import logging
import os
import sys
from datetime import date, datetime, timedelta, timezone

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import and_, or_, select, text as _sa_text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_object_session

from config import AsyncSessionLocal
from models.database import Movie
from services.movie_factory import extract_release_dates_map
from services.omdb_client import OMDbClient, parse_oscar_wins, split_omdb_csv
from services.tmdb_client import TMDBClient, extract_extended_tmdb_metadata

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)
logging.getLogger("httpx").setLevel(logging.WARNING)

_STRATEGY_FILTERS = {
    "recent": (7, lambda now: (Movie.year >= now.year - 1,)),
    "mid": (30, lambda now: (Movie.year >= now.year - 5, Movie.year < now.year - 1)),
    "classic": (90, lambda now: (Movie.year < now.year - 5,)),
}

_TMDB_TRUTHY_FIELDS = (
    ("runtime", "runtime"),
    ("overview", "overview"),
    ("original_language", "original_language"),
    ("keywords_flat", "keywords"),
    ("directors", "directors"),
    ("overview_es", "overview_es"),
    ("tagline", "tagline"),
    ("tagline_es", "tagline_es"),
    ("backdrop_path", "backdrop_path"),
)


async def get_movies_to_refresh(db, strategy: str, limit: int, force: bool = False) -> list:
    """Pick movies due for refresh (`force=True` skips age/threshold filters)."""
    now = datetime.utcnow()
    days, year_clauses = _STRATEGY_FILTERS.get(strategy, _STRATEGY_FILTERS["classic"])
    query = select(Movie).where(*year_clauses(now))
    if not force:
        threshold = now - timedelta(days=days)
        query = query.where(or_(Movie.last_metadata_refresh.is_(None), Movie.last_metadata_refresh < threshold))
    # Nulls first so never-refreshed films are prioritized instead of drifting at the end.
    query = query.order_by(Movie.last_metadata_refresh.asc().nulls_first())
    return (await db.execute(query.limit(limit))).scalars().all()


async def _guardar_disponibilidad(movie: Movie, tmdb_data: dict) -> None:
    """Persist flatrate streaming availability from TMDB details, clearing removed countries."""
    from sqlalchemy.dialects.postgresql import insert as _pg_insert
    from models.database import MovieAvailability
    from services.provider_service import es_ruido

    datos = (tmdb_data or {}).get("providers_data")
    if not isinstance(datos, dict):
        return
    try:
        sesion = async_object_session(movie)
    except Exception:
        return
    if sesion is None:
        return
    ahora = datetime.now(timezone.utc)
    paises = [k for k in datos if isinstance(k, str) and len(k) == 2]
    limpiar = (
        update(MovieAvailability)
        .where(MovieAvailability.movie_id == movie.id, MovieAvailability.providers != _sa_text("'[]'::jsonb"))
        .values(providers=[], last_updated=ahora)
    )
    if paises:
        limpiar = limpiar.where(MovieAvailability.country_code.not_in(paises))
    await sesion.execute(limpiar)
    for pais, bloque in datos.items():
        if not isinstance(pais, str) or len(pais) != 2:
            continue
        provs = [
            {"provider_id": p.get("provider_id"), "provider_name": p.get("provider_name")}
            for p in (bloque or {}).get("flatrate") or []
            if p.get("provider_id") and not es_ruido(p.get("provider_name"))
        ]
        stmt = _pg_insert(MovieAvailability).values(
            movie_id=movie.id, country_code=pais, providers=provs, last_updated=ahora,
        ).on_conflict_do_update(
            index_elements=["movie_id", "country_code"], set_={"providers": provs, "last_updated": ahora}
        )
        await sesion.execute(stmt)


def _parse_iso_date(val) -> date | None:
    try:
        return date.fromisoformat(str(val)[:10])
    except (TypeError, ValueError):
        return None


async def refresh_movie(movie: Movie, tmdb: TMDBClient, omdb: OMDbClient) -> bool:
    try:
        tmdb_data = await tmdb.get_movie_details(movie.tmdb_id, force_refresh=True)
        if not tmdb_data:
            return False

        for key in ("vote_count", "vote_average", "popularity"):
            setattr(movie, key, tmdb_data.get(key, getattr(movie, key)))
        if tmdb_data.get("poster_path") is not None:
            movie.poster_path = tmdb_data["poster_path"]
        if genres := tmdb_data.get("genres"):
            movie.genres = [g["name"] for g in genres]
        for src, dst in _TMDB_TRUTHY_FIELDS:
            if tmdb_data.get(src):
                setattr(movie, dst, tmdb_data[src])

        if "title_es" in tmdb_data:
            movie.title_es = tmdb_data["title_es"]

        ext = extract_extended_tmdb_metadata(tmdb_data)
        if ext["cast"] or tmdb_data.get("cast"):
            movie.cast = ext["cast"] or tmdb_data["cast"]
        if "production_companies" in tmdb_data or "production_companies_flat" in tmdb_data:
            movie.production_companies = ext["production_companies"]
        if "credits" in tmdb_data:
            for col in ("writers", "composers", "cinematographers"):
                setattr(movie, col, ext[col])
        else:
            for col in ("writers", "composers", "cinematographers"):
                if tmdb_data.get(col) is not None:
                    setattr(movie, col, ext[col])
        for col, keys in (("budget", ("budget", "budget_clean")), ("revenue", ("revenue", "revenue_clean"))):
            if any(k in tmdb_data for k in keys) and ext[col] is not None:
                setattr(movie, col, ext[col])
        if "videos" in tmdb_data or "videos_clean" in tmdb_data:
            movie.videos = ext["videos"]
        if not movie.imdb_id and (new_imdb := (tmdb_data.get("imdb_id") or "").strip() or None):
            movie.imdb_id = new_imdb
        if tmdb_data.get("adult") is not None:
            movie.is_adult = bool(tmdb_data["adult"])
        if isinstance(collection := tmdb_data.get("belongs_to_collection"), dict):
            movie.collection_id, movie.collection_name = collection.get("id"), collection.get("name")

        if movie.imdb_id:
            if omdb_data := await omdb.fetch_movie_data(movie.imdb_id):
                raw_votes = (omdb_data.imdbVotes or "").replace(",", "").strip()
                if raw_votes.isdigit():
                    movie.imdb_vote_count = int(raw_votes)
                for src, dst, cast in (("imdbRating", "imdb_rating", float), ("Metascore", "metacritic_rating", int)):
                    if (val := getattr(omdb_data, src, None)) and val != "N/A":
                        try:
                            setattr(movie, dst, cast(val))
                        except ValueError:
                            pass
                if omdb_data.Rated and omdb_data.Rated != "N/A":
                    movie.mpaa_rating = omdb_data.Rated
                if omdb_data.Awards and omdb_data.Awards != "N/A":
                    movie.awards_text = omdb_data.Awards
                    movie.oscar_wins = parse_oscar_wins(omdb_data.Awards)
                if countries := split_omdb_csv(omdb_data.Country):
                    movie.omdb_countries = countries
                if languages := split_omdb_csv(omdb_data.Language):
                    movie.omdb_languages = languages
            if max(movie.vote_count or 0, movie.imdb_vote_count or 0) >= 10:
                if (vb := omdb.score_row(movie)).score is not None:
                    movie.vectorbox_score = vb.score

        if fresh_dates := extract_release_dates_map(tmdb_data):
            movie.release_dates = fresh_dates
        if isinstance(rd := movie.release_dates, dict) and rd:
            if rd.get("ES"):
                movie.release_date_es = _parse_iso_date(rd["ES"]) or movie.release_date_es
            if rd.get("US"):
                movie.release_date_us = _parse_iso_date(rd["US"]) or movie.release_date_us
            if todas := [d for d in (_parse_iso_date(v) for v in rd.values()) if d]:
                movie.release_date_ww = min(todas)

        await _guardar_disponibilidad(movie, tmdb_data)

        if movie.is_upcoming:
            today = date.today()
            if (
                (movie.release_date_es and movie.release_date_es <= today)
                or (movie.release_date_us and movie.release_date_us <= today and not movie.release_date_es)
                or (movie.release_date_ww and movie.release_date_ww <= today)
            ):
                movie.is_upcoming = False
        movie.last_metadata_refresh = datetime.utcnow()
        return True
    except Exception as e:
        logger.warning(f"Failed to refresh movie {getattr(movie, 'id', None)} ({movie.title}): {e}")
        return False


async def mark_released_upcoming(db: AsyncSession) -> int:
    today = date.today()
    result = await db.execute(
        update(Movie)
        .where(Movie.is_upcoming.is_(True))
        .where(or_(
            Movie.release_date_es <= today,
            and_(Movie.release_date_us <= today, Movie.release_date_es.is_(None)),
            Movie.release_date_ww <= today,
        ))
        .values(is_upcoming=False)
    )
    await db.commit()
    return result.rowcount


async def sync_refreshed_qdrant_payloads(qdrant, movies: list[Movie]) -> int:
    """Sync Qdrant payloads for refreshed movies without overwriting vectors."""
    from qdrant_client import models as qm
    from models.external_schemas import qdrant_payload

    ops = [
        qm.SetPayloadOperation(set_payload=qm.SetPayload(payload=qdrant_payload(m), points=[int(m.tmdb_id)]))
        for m in movies if getattr(m, "tmdb_id", None) is not None
    ]
    for i in range(0, len(ops), 100):
        await qdrant.client.batch_update_points(
            collection_name=qdrant.COLLECTION_NAME, update_operations=ops[i : i + 100], wait=True
        )
    return len(ops)


async def run(strategy: str, limit: int, dry_run: bool, force: bool = False, sync_qdrant: bool = True) -> None:
    strategies = ["recent", "mid", "classic"] if strategy == "all" else [strategy]
    tmdb, omdb = TMDBClient(), OMDbClient()
    qdrant = None
    if sync_qdrant and not dry_run:
        from services.qdrant_service import QdrantService
        qdrant = QdrantService()
    try:
        if not dry_run:
            async with AsyncSessionLocal() as db:
                logger.info(f"[Upcoming sweep] Marked {await mark_released_upcoming(db)} movies non-upcoming")
        for s in strategies:
            async with AsyncSessionLocal() as db:
                movies = await get_movies_to_refresh(db, s, limit, force=force)
                logger.info(f"[{s}] Found {len(movies)} movies due for refresh (dry_run={dry_run})")
                if dry_run:
                    continue
                refreshed = [m for m in movies if await refresh_movie(m, tmdb, omdb)]
                await db.commit()
                if qdrant is not None and refreshed:
                    synced = await sync_refreshed_qdrant_payloads(qdrant, refreshed)
                    logger.info(f"[{s}] Synced {synced} payloads to Qdrant")
                logger.info(f"[{s}] Refreshed {len(refreshed)}/{len(movies)} movies")
    finally:
        await tmdb.aclose()
        await omdb.close()
        if qdrant is not None:
            await qdrant.aclose()


def main():
    parser = argparse.ArgumentParser(description="Refresh movie metadata from TMDB/OMDb")
    parser.add_argument("--strategy", choices=["recent", "mid", "classic", "all"], default="recent")
    parser.add_argument("--limit", type=int, default=100)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--no-qdrant", action="store_true")
    args = parser.parse_args()
    asyncio.run(run(args.strategy, args.limit, args.dry_run, force=args.force, sync_qdrant=not args.no_qdrant))


if __name__ == "__main__":
    main()
