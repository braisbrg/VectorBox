import logging
import asyncio
from datetime import datetime, timedelta, timezone
from typing import List, Dict, Optional, Set
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update, delete
from sqlalchemy.dialects.postgresql import insert

from models.database import MovieAvailability, Movie
from services.tmdb_client import TMDBClient

logger = logging.getLogger(__name__)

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
        country_code = (country_code or "ES").upper()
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

    async def get_providers_batch(self, movie_ids: List[int], country_code: str = "ES") -> Dict[int, List[Dict]]:
        """
        Efficiently get providers for multiple movies.
        Returns a map of movie_id -> list of provider dicts.
        """
        if not movie_ids:
            return {}
        country_code = (country_code or "ES").upper()

        # 1. Check DB for all movies
        stmt = select(MovieAvailability).where(
            MovieAvailability.movie_id.in_(movie_ids),
            MovieAvailability.country_code == country_code
        )
        result = await self.db.execute(stmt)
        availabilities = result.scalars().all()
        
        availability_map = {a.movie_id: a for a in availabilities}
        
        # Identify missing or stale movies
        missing_ids = []
        final_results = {}
        
        for mid in movie_ids:
            avail = availability_map.get(mid)
            if avail and avail.last_updated > datetime.now(timezone.utc) - timedelta(days=self.CACHE_DURATION_DAYS):
                final_results[mid] = avail.providers or []
            else:
                missing_ids.append(mid)
                
        if not missing_ids:
            return final_results
            
        # 2. Fetch missing from TMDB
        movie_stmt = select(Movie).where(Movie.id.in_(missing_ids))
        movie_res = await self.db.execute(movie_stmt)
        movies = movie_res.scalars().all()
        
        # Release implicit read transaction locks before HTTP batch call
        await self.db.commit()
        
        # Concurrent Fetching
        tasks = [self.tmdb.get_watch_providers(movie.tmdb_id, country_code) for movie in movies]
        # Return exceptions=True to prevent one failure from crashing the batch
        tmdb_results = await asyncio.gather(*tasks, return_exceptions=True)
        
        # PERF-1: accumulate all upsert rows and write them in ONE statement +
        # ONE commit after the loop, instead of an execute()+commit() per movie
        # (was 20 round-trips + 20 commits for a 20-movie watchlist refresh on a
        # hot path).
        now = datetime.now(timezone.utc)
        rows_to_upsert = []
        for i, movie in enumerate(movies):
            providers_data = tmdb_results[i]

            if isinstance(providers_data, Exception) or not providers_data:
                if isinstance(providers_data, Exception):
                     logger.error(f"Failed to fetch providers for movie {movie.id}: {providers_data}")
                final_providers = []
                # TMDBClient returns None on error — skip caching network failures.
                if providers_data is None:
                    continue
            else:
                 providers_list = []
                 for provider_type in ["flatrate", "free"]:
                     if provider_type in providers_data:
                         for p in providers_data[provider_type]:
                             if es_ruido(p.get("provider_name")):
                                 continue
                             providers_list.append({
                                 "provider_id": p["provider_id"],
                                 "provider_name": p["provider_name"]
                             })

                 unique_providers = {p["provider_id"]: p for p in providers_list}.values()
                 final_providers = list(unique_providers)

            final_results[movie.id] = final_providers
            rows_to_upsert.append({
                "movie_id": movie.id,
                "country_code": country_code,
                "providers": final_providers,
                "last_updated": now,
            })

        # Single bulk upsert — avoids UniqueViolationError on concurrent requests.
        if rows_to_upsert:
            upsert_stmt = insert(MovieAvailability).values(rows_to_upsert)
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
                logger.error(f"Failed to bulk-upsert providers for {len(rows_to_upsert)} movies: {e}")

        return final_results

    async def save_providers(self, movie_id: int, country_code: str, providers_raw: List[Dict]):
        """
        Save providers data directly (without fetching).
        Used during ingestion when data is pre-fetched via super-request.
        """
        # Deduplicate and Format
        providers_list = []
        for p in providers_raw:
             # JustWatch raw format usually has provider_id, provider_name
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
        except Exception as e:
            logger.error(f"Failed to save providers via upsert: {e}")
            raise
