import logging
import asyncio
from datetime import datetime, timedelta, timezone
from typing import List, Dict, Optional, Set
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update, delete
from sqlalchemy.dialects.postgresql import insert

from models.database import MovieAvailability, Movie
from utils.countries import normalize_country_code
from services.tmdb_client import TMDBClient

logger = logging.getLogger(__name__)

_PROVIDER_REFRESH_SEM = asyncio.Semaphore(4)
_INFLIGHT_REFRESHES: Set[tuple[int, str]] = set()
_BG_TASKS: Set[asyncio.Task] = set()

# Variantes que son RUIDO para el usuario, filtradas al ESCRIBIR para que ninguna
# superficie tenga que acordarse (ficha, filtros, filas, "se va pronto"). Son 19 de los
# 55 proveedores distintos de ES — más de un tercio — y de dos clases:
#
#   · "X with Ads"        -> el MISMO servicio con el plan barato. "Netflix Standard with
#                            Ads" (1.623 películas) junto a "Netflix" es la misma entrada
#                            dos veces.
#   · "X Amazon Channel"  -> suscripción de PAGO APARTE dentro de Prime. Con Prime a secas
#                            no puedes verla, así que anunciarla como disponible miente.
#                            Es lo que hacía que "se va de Prime" saliera sobre películas
#                            que el usuario no podía ver (Frantic, Payback — 2026-08-19).
def es_ruido(nombre: str | None) -> bool:
    n = (nombre or "").lower()
    return "amazon channel" in n or "with ads" in n


class ProviderService:
    """
    Service to handle persistent caching of streaming providers.
    Replaces/Augments Redis caching with PostgreSQL storage for efficient joins.
    """
    
    CACHE_DURATION_DAYS = 7
    
    def __init__(self, db: AsyncSession, tmdb: TMDBClient):
        self.db = db
        self.tmdb = tmdb
        
    async def get_providers(self, movie_id: int, country_code: str = "ES") -> List[Dict]:
        """
        Get providers for a single movie.
        Returns list of dicts: [{"provider_id": 123, "provider_name": "Netflix"}, ...]
        """
        country_code = normalize_country_code(country_code)
        # 1. Check DB
        stmt = select(MovieAvailability).where(
            MovieAvailability.movie_id == movie_id,
            MovieAvailability.country_code == country_code
        )
        result = await self.db.execute(stmt)
        availability = result.scalar_one_or_none()
        
        if availability:
            # Check freshness
            if availability.last_updated > datetime.now(timezone.utc) - timedelta(days=self.CACHE_DURATION_DAYS):
                return availability.providers or []
            else:
                logger.info(f"Provider cache stale for movie {movie_id}, refreshing...")
        
        # 2. Fetch from TMDB
        movie_stmt = select(Movie).where(Movie.id == movie_id)
        movie_res = await self.db.execute(movie_stmt)
        movie = movie_res.scalar_one_or_none()
        
        # Release implicit read transaction locks before HTTP call
        await self.db.commit()
        
        if not movie:
            logger.warning(f"Movie {movie_id} not found in DB")
            return []
            
        providers_data = await self.tmdb.get_watch_providers(movie.tmdb_id, country_code)
        
        # Extract flatrate providers
        providers_list = []
        if providers_data:
            for provider_type in ["flatrate", "free"]:
                if provider_type in providers_data:
                    for p in providers_data[provider_type]:
                        if es_ruido(p.get("provider_name")):
                            continue
                        providers_list.append({
                            "provider_id": p["provider_id"],
                            "provider_name": p["provider_name"]
                        })
        
        # Deduplicate by ID
        unique_providers = {p["provider_id"]: p for p in providers_list}.values()
        final_providers = list(unique_providers)
        
        # 3. Upsert into DB — avoids UniqueViolationError on concurrent requests
        upsert_stmt = insert(MovieAvailability).values(
            movie_id=movie_id,
            country_code=country_code,
            providers=final_providers,
            last_updated=datetime.now(timezone.utc)
        ).on_conflict_do_update(
            index_elements=["movie_id", "country_code"],
            set_={"providers": final_providers, "last_updated": datetime.now(timezone.utc)}
        )
        try:
            await self.db.execute(upsert_stmt)
            await self.db.commit()
        except Exception as e:
            await self.db.rollback()
            logger.error(f"DB commit failed in get_providers: {e}")
            raise
        
        return final_providers

    @staticmethod
    def _extract_flatrate(providers_data: Dict) -> List[Dict]:
        providers_list = []
        for provider_type in ("flatrate", "free"):
            for p in providers_data.get(provider_type) or ():
                if es_ruido(p.get("provider_name")):
                    continue
                providers_list.append({
                    "provider_id": p["provider_id"],
                    "provider_name": p["provider_name"],
                })
        return list({p["provider_id"]: p for p in providers_list}.values())

    @classmethod
    def _schedule_background_refresh(cls, movie_ids: List[int], country_code: str, tmdb: Optional[TMDBClient]) -> None:
        if not movie_ids or tmdb is None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        pending = [mid for mid in movie_ids if (mid, country_code) not in _INFLIGHT_REFRESHES][:100]
        if not pending:
            return
        for mid in pending:
            _INFLIGHT_REFRESHES.add((mid, country_code))

        async def _worker() -> None:
            from config import AsyncSessionLocal
            try:
                async with _PROVIDER_REFRESH_SEM:
                    async with AsyncSessionLocal() as session:
                        await ProviderService(session, tmdb)._fetch_and_upsert_ids(pending, country_code)
            except Exception as e:
                logger.warning("Background provider refresh failed (%s, %d ids): %s", country_code, len(pending), e)
            finally:
                for mid in pending:
                    _INFLIGHT_REFRESHES.discard((mid, country_code))

        task = loop.create_task(_worker())
        _BG_TASKS.add(task)
        task.add_done_callback(_BG_TASKS.discard)

    async def _fetch_and_upsert_ids(self, movie_ids: List[int], country_code: str) -> Dict[int, List[Dict]]:
        if not movie_ids:
            return {}
        movies = (await self.db.execute(select(Movie).where(Movie.id.in_(movie_ids)))).scalars().all()
        await self.db.commit()

        sem = asyncio.Semaphore(6)

        async def _bounded_fetch(tmdb_id: int):
            async with sem:
                return await self.tmdb.get_watch_providers(tmdb_id, country_code)

        tmdb_results = await asyncio.gather(
            *[_bounded_fetch(movie.tmdb_id) for movie in movies],
            return_exceptions=True,
        )

        now = datetime.now(timezone.utc)
        rows_to_upsert = []
        fetched: Dict[int, List[Dict]] = {}
        for movie, providers_data in zip(movies, tmdb_results):
            if isinstance(providers_data, Exception):
                logger.error(f"Failed to fetch providers for movie {movie.id}: {providers_data}")
                continue
            if providers_data is None:
                continue
            final_providers = self._extract_flatrate(providers_data) if providers_data else []

            fetched[movie.id] = final_providers
            rows_to_upsert.append({
                "movie_id": movie.id,
                "country_code": country_code,
                "providers": final_providers,
                "last_updated": now,
            })

        if rows_to_upsert:
            CHUNK_SIZE = 500
            for start in range(0, len(rows_to_upsert), CHUNK_SIZE):
                chunk = rows_to_upsert[start : start + CHUNK_SIZE]
                upsert_stmt = insert(MovieAvailability).values(chunk)
                upsert_stmt = upsert_stmt.on_conflict_do_update(
                    index_elements=["movie_id", "country_code"],
                    set_={
                        "providers": upsert_stmt.excluded.providers,
                        "last_updated": upsert_stmt.excluded.last_updated,
                    },
                )
                try:
                    await self.db.execute(upsert_stmt)
                    await self.db.commit()
                except Exception as e:
                    await self.db.rollback()
                    logger.error(f"Failed to bulk-upsert providers for {len(chunk)} movies: {e}")

        return fetched

    async def get_providers_batch(
        self,
        movie_ids: List[int],
        country_code: str = "ES",
        *,
        max_live_fetches: int = 20,
    ) -> Dict[int, List[Dict]]:
        """Get providers for multiple movies with stale-while-revalidate off-request refresh."""
        if not movie_ids:
            return {}
        movie_ids = list(dict.fromkeys(movie_ids))
        country_code = normalize_country_code(country_code)

        stmt = select(MovieAvailability).where(
            MovieAvailability.movie_id.in_(movie_ids),
            MovieAvailability.country_code == country_code,
        )
        availabilities = (await self.db.execute(stmt)).scalars().all()
        availability_map = {a.movie_id: a for a in availabilities}

        cutoff = datetime.now(timezone.utc) - timedelta(days=self.CACHE_DURATION_DAYS)
        missing_ids: List[int] = []
        stale_ids: List[int] = []
        final_results: Dict[int, List[Dict]] = {}

        for mid in movie_ids:
            avail = availability_map.get(mid)
            if avail:
                final_results[mid] = avail.providers or []
                if avail.last_updated <= cutoff:
                    stale_ids.append(mid)
            else:
                missing_ids.append(mid)

        live_missing = missing_ids[:max_live_fetches]
        deferred_missing = missing_ids[max_live_fetches:]
        if stale_ids or deferred_missing:
            self._schedule_background_refresh(stale_ids + deferred_missing, country_code, self.tmdb)

        if live_missing:
            final_results.update(await self._fetch_and_upsert_ids(live_missing, country_code))

        return final_results

    async def save_providers(self, movie_id: int, country_code: str, providers_raw: List[Dict]):
        """
        Save providers data directly (without fetching).
        Used during ingestion when data is pre-fetched via super-request.
        """
        country_code = normalize_country_code(country_code)
        # Deduplicate and Format (dropping noisy aggregator/channel rows)
        providers_list = []
        for p in providers_raw:
            if es_ruido(p.get("provider_name")):
                continue
            providers_list.append({
                "provider_id": p["provider_id"],
                "provider_name": p["provider_name"]
            })

        unique_providers = {p["provider_id"]: p for p in providers_list}.values()
        final_providers = list(unique_providers)

        # Upsert into DB
        stmt = insert(MovieAvailability).values(
            movie_id=movie_id,
            country_code=country_code,
            providers=final_providers,
            last_updated=datetime.now(timezone.utc)
        ).on_conflict_do_update(
            index_elements=["movie_id", "country_code"],
            set_={"providers": final_providers, "last_updated": datetime.now(timezone.utc)}
        )
        try:
            await self.db.execute(stmt)
            await self.db.commit()
        except Exception as e:
            await self.db.rollback()
            logger.error(f"Failed to save providers via upsert: {e}")
            raise
