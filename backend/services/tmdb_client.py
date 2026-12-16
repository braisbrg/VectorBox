"""
TMDB API Client with Redis caching and rate limiting
Security: API key protection, rate limiting, input sanitization
"""
import httpx
import redis.asyncio as redis
import json
import asyncio
import os
import random
import re
import unicodedata
from typing import Optional, Dict, List
from datetime import timedelta
import logging

# Same floor the enricher refuses below — if these two drift, this client hands it
# text it will always reject. cinematic_enricher imports only llm_models, so no cycle.
from services.cinematic_enricher import MIN_OVERVIEW_CHARS
from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger(__name__)

# Los dos idiomas de la interfaz, en el formato que TMDB espera. El inglés no
# está: es el valor por defecto de la API, así que pedirlo es una clave de caché
# de más para la misma respuesta.
TMDB_LANGS = {"es": "es-ES"}

_YOUTUBE_KEY_RE = re.compile(r"^[A-Za-z0-9_-]{6,32}$")
_WRITER_JOBS = ("Screenplay", "Writer", "Story")
_COMPOSER_JOBS = ("Original Music Composer", "Music")
_ALLOWED_VIDEO_TYPES = ("Trailer", "Teaser")


def _dedupe_strs(items, limit: int) -> List[str]:
    seen: set[str] = set()
    out: list[str] = []
    for raw in items or ():
        s = (raw.get("name") if isinstance(raw, dict) else raw) or ""
        s = str(s).strip()
        if s and s not in seen:
            seen.add(s)
            out.append(s)
            if len(out) >= limit:
                break
    return out


def _positive_int(val) -> Optional[int]:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    n = int(val)
    return n if n > 0 else None


def extract_extended_tmdb_metadata(data: Optional[dict]) -> dict:
    """Extract normalized studios, crew (writers/composers/DoP), top-8 cast,
    positive budget/revenue, and curated top-3 YouTube trailers/teasers from TMDB payload."""
    d = data or {}
    credits = d.get("credits") or {}
    crew = credits.get("crew") or []

    # Cast: top 8 sorted by billing order; falls back to pre-extracted list
    raw_cast = credits.get("cast")
    if isinstance(raw_cast, list) and raw_cast:
        sorted_cast = sorted(raw_cast, key=lambda x: x.get("order", 999) if isinstance(x, dict) else 999)
        cast = _dedupe_strs(sorted_cast, 8)
    else:
        cast = _dedupe_strs(d.get("cast"), 8)

    # Production companies (studios): prefer raw TMDB objects or pre-flattened list
    raw_companies = d.get("production_companies")
    if raw_companies is None:
        raw_companies = d.get("production_companies_flat")
    production_companies = _dedupe_strs(raw_companies, 10)

    # Writers: Screenplay + Writer first, then Story
    writers_raw = [m.get("name") for job in _WRITER_JOBS for m in crew if isinstance(m, dict) and m.get("job") == job]
    writers = _dedupe_strs(writers_raw, 5) or _dedupe_strs(d.get("writers"), 5)

    # Composers: Original Music Composer first, fallback to Music
    prim_comp = [m.get("name") for m in crew if isinstance(m, dict) and m.get("job") == "Original Music Composer"]
    comp_src = prim_comp or [m.get("name") for m in crew if isinstance(m, dict) and m.get("job") == "Music"]
    composers = _dedupe_strs(comp_src, 3) or _dedupe_strs(d.get("composers"), 3)

    # Cinematographers: Director of Photography
    dop_raw = [m.get("name") for m in crew if isinstance(m, dict) and m.get("job") == "Director of Photography"]
    cinematographers = _dedupe_strs(dop_raw, 3) or _dedupe_strs(d.get("cinematographers"), 3)

    # Budget / revenue: keep strictly positive integers (BIGINT-safe)
    budget = _positive_int(d.get("budget")) or _positive_int(d.get("budget_clean"))
    revenue = _positive_int(d.get("revenue")) or _positive_int(d.get("revenue_clean"))

    # Videos: curated top-3 YouTube Trailer/Teaser
    raw_videos_block = d.get("videos")
    if isinstance(raw_videos_block, dict):
        raw_videos = raw_videos_block.get("results") or []
    elif isinstance(raw_videos_block, list):
        raw_videos = raw_videos_block
    else:
        raw_videos = d.get("videos_clean") or []

    candidates = []
    for v in raw_videos:
        if not isinstance(v, dict):
            continue
        if v.get("site", "YouTube") != "YouTube":
            continue
        vtype = v.get("type")
        if vtype not in _ALLOWED_VIDEO_TYPES:
            continue
        key = (v.get("key") or "").strip()
        if not _YOUTUBE_KEY_RE.fullmatch(key):
            continue
        lang = (v.get("iso_639_1") or v.get("lang") or "en").strip().lower()
        candidates.append({
            "key": key,
            "name": (v.get("name") or "").strip()[:200],
            "type": vtype,
            "official": bool(v.get("official", False)),
            "lang": lang or "en",
            "_pub": str(v.get("published_at") or ""),
        })

    # Sort newest published_at first among equal priority tier (Timsort is stable)
    candidates.sort(key=lambda x: x["_pub"], reverse=True)
    candidates.sort(key=lambda x: (
        not x["official"],
        0 if x["type"] == "Trailer" else 1,
        0 if x["lang"] == "en" else (1 if x["lang"] == "es" else 2),
    ))
    videos: list[dict] = []
    seen_keys: set[str] = set()
    for c in candidates:
        if c["key"] in seen_keys:
            continue
        seen_keys.add(c["key"])
        videos.append({k: c[k] for k in ("key", "name", "type", "official", "lang")})
        if len(videos) >= 3:
            break

    return {
        "cast": cast,
        "production_companies": production_companies,
        "writers": writers,
        "composers": composers,
        "cinematographers": cinematographers,
        "budget": budget,
        "revenue": revenue,
        "videos": videos,
    }


def pick_primary_trailer_key(videos: Optional[List[dict]]) -> Optional[str]:
    """Return the primary YouTube video key from curated `videos` JSONB, or None."""
    if not isinstance(videos, list) or not videos:
        return None
    first = videos[0]
    if isinstance(first, dict):
        key = (first.get("key") or "").strip()
        if key and _YOUTUBE_KEY_RE.fullmatch(key):
            return key
    return None


def pick_fallback_overview(
    original_language: Optional[str], usable_overviews: Dict[str, str]
) -> tuple[Optional[str], Optional[str]]:
    """Choose a synopsis when TMDB has none in English. Returns (lang_code, text).

    Order: the film's own language (closest to how it was written), then Spanish
    (the other UI locale), then anything at all — any real synopsis beats none,
    because the enricher turns it into English prose either way.
    """
    for code in (original_language, "es", *usable_overviews):
        if code and code in usable_overviews:
            return code, usable_overviews[code]
    return None, None


def _norm_title(title: Optional[str]) -> str:
    """Título comparable: sin acentos, sin mayúsculas, sin puntuación, `&` = `and`."""
    t = unicodedata.normalize("NFKD", title or "").encode("ascii", "ignore").decode().lower()
    return " ".join(re.sub(r"[^a-z0-9]+", " ", t.replace("&", " and ")).split())


def _year_of(result: Dict) -> Optional[int]:
    rd = (result.get("release_date") or "")[:4]
    return int(rd) if rd.isdigit() else None


def pick_search_result(
    results: List[Dict], title: str, year: Optional[int] = None, *, strict: bool = False
) -> Optional[Dict]:
    """Elige entre los resultados de `/search/movie` el que ES la película buscada.

    Antes se devolvía `results[0]`, el más popular para TMDB, se pareciera o no.
    Medido el 2026-11-03: 18 filas del catálogo llevaban la URI de Letterboxd de
    OTRA película, y 7 valoraciones de 2 usuarios apuntaban a la película
    equivocada — «X-Men» (2000) era *X-Men: The Mutant Watch*, «X2» un webcast,
    «Here We Are» *We Are Here*.

    Gana el resultado cuyo título (o título original) coincide con el buscado, y
    entre ésos el de año más cercano. Con `strict`, si ninguno coincide, si el más
    cercano se va más de un año o si quedan homónimos empatados (dos «Piggy» de
    2018), no hay resultado: una película que falta se ve en el import y el import
    puede preguntar a Letterboxd; una equivocada envenena el perfil sin que nadie
    lo note. Sin `strict` (la Magic Box, el seed) se mantiene el primero como
    último recurso.
    """
    if not results:
        return None
    want = _norm_title(title)
    exact = [r for r in results
             if want and want in (_norm_title(r.get("title")), _norm_title(r.get("original_title")))]
    if exact:
        def dist(r):
            return 0 if year is None else (abs(_year_of(r) - year) if _year_of(r) else 99)
        # min se queda con el primero de los empatados: fuera de `strict`, manda el orden de TMDB.
        best = min(exact, key=dist)
        if strict and sum(dist(r) == dist(best) for r in exact) > 1:
            return None
        if strict and year is not None and _year_of(best) is None:
            return None
        if year is None or _year_of(best) is None or dist(best) <= 1:
            return best
    return None if strict else results[0]


class TMDBClient:
    """TMDB API wrapper with intelligent caching, rate limiting, and connection pooling"""
    
    RATE_LIMIT_DELAY = 0.05  # 20 requests/second spacing under TMDB's ~40/s limit
    
    def __init__(self, client: Optional[httpx.AsyncClient] = None):
        self.api_key = os.getenv("TMDB_API_KEY")
        self.read_token = os.getenv("TMDB_READ_TOKEN")
        self.redis_url = os.getenv("REDIS_URL", "redis://localhost:6379")
        self.redis_client: Optional[redis.Redis] = None
        self.last_request_time = 0
        self._next_request_time = 0.0
        self._semaphore = asyncio.Semaphore(10)
        
        # [RESILIENCE] Circuit Breaker
        self.cb_state = "CLOSED" # CLOSED, OPEN, HALF-OPEN
        self.cb_failure_count = 0
        self.cb_threshold = 3
        self.cb_reset_timeout = 60 # seconds
        self.cb_last_failure_time = 0
        
        self.base_url = "https://api.themoviedb.org/3"
        
        self.headers = {
            "accept": "application/json",
            "User-Agent": "VectorBox/1.0" # Keep User-Agent
        }
        
        if self.read_token:
            self.headers["Authorization"] = f"Bearer {self.read_token}"
        elif self.api_key:
            # Fallback to query param if needed, but modern TMDB prefers Bearer
            pass
        else:
            logger.warning("No TMDB API Key or Read Token found in environment!")
            
        self._external_client = client
        
        # [INFRASTRUCTURE RESILIENCE] Connection Pooling
        limits = httpx.Limits(max_keepalive_connections=20, max_connections=40)
        timeout = httpx.Timeout(20.0, connect=5.0)

        self.client = client if client else httpx.AsyncClient(
            base_url=self.base_url, # Use self.base_url
            headers=self.headers,
            limits=limits,
            timeout=timeout,
            http2=True,
            verify=True
        )
        self._lock = asyncio.Lock() # Added lock
    
    async def close(self):
        """Full cleanup: detach shared Redis handle and close owned httpx pool."""
        self.redis_client = None
        if not self._external_client and self.client:
            await self.client.aclose()

    async def _get_redis(self) -> redis.Redis:
        """Return the shared loop-scoped Redis client."""
        if not self.redis_client:
            from services.cache_service import get_shared_redis
            self.redis_client = get_shared_redis(self.redis_url)
        return self.redis_client

    async def _cached_fetch(self, cache_key: str, ttl: timedelta, fetch_fn, *, default=None):
        """Return JSON from Redis or invoke `fetch_fn()`, caching non-None results."""
        r = await self._get_redis()
        cached = await r.get(cache_key)
        if cached:
            return json.loads(cached)
        value = await fetch_fn()
        if value is not None:
            await r.setex(cache_key, ttl, json.dumps(value))
            return value
        return default
    
    async def _rate_limit(self):
        """Enforce serialized token-slot pacing across concurrent tasks."""
        loop = asyncio.get_running_loop()
        async with self._lock:
            now = loop.time()
            target = max(now, getattr(self, "_next_request_time", 0.0))
            wait = target - now
            self._next_request_time = target + self.RATE_LIMIT_DELAY
            self.last_request_time = target
        if wait > 0:
            await asyncio.sleep(wait)
    
    async def _make_request(self, endpoint: str, params: Dict = None) -> Optional[Dict]:
        """Make HTTP request with error handling and rate limiting and retry logic"""
        # [RESILIENCE] Circuit Breaker Check
        current_time = asyncio.get_running_loop().time()
        if self.cb_state == "OPEN":
            if current_time - self.cb_last_failure_time > self.cb_reset_timeout:
                logger.info("TMDB Circuit Breaker entering HALF-OPEN state.")
                self.cb_state = "HALF-OPEN"
            else:
                # Fail fast
                logger.warning(f"TMDB Circuit Breaker OPEN, failing fast for {endpoint}")
                return None

        await self._rate_limit()
        
        # [ZERO-LEAK] params passed per-request. Headers already set in __init__.
        
        retries = 3
        base_delay = 1.0 # seconds
        
        for attempt in range(retries):
            try:
                async with self._semaphore:
                    response = await self.client.get(endpoint, params=params)
                
                if response.status_code == 429: # Rate limited
                    delay = base_delay * (2 ** attempt) + random.uniform(0, 0.5)
                    logger.warning(f"TMDB Rate limit hit for {endpoint}. Retrying in {delay:.2f}s... (Attempt {attempt+1}/{retries})")
                    await asyncio.sleep(delay)
                    continue # Try again
                
                response.raise_for_status() # Raise for other HTTP errors (4xx, 5xx)
                
                # Success - Reset Circuit Breaker
                if self.cb_state != "CLOSED":
                    logger.info("TMDB Circuit Breaker recovered (CLOSED).")
                    self.cb_state = "CLOSED"
                    self.cb_failure_count = 0
                
                # Parse JSON response
                return json.loads(response.content)
                
            except httpx.HTTPStatusError as e:
                logger.error(f"TMDB API error {e.response.status_code}: {endpoint}")
                if e.response.status_code == 429:  # Rate limited
                    logger.warning("TMDB rate limit hit, backing off...")
                    await asyncio.sleep(2)
                elif e.response.status_code in (502, 503, 504):
                    # Gateway/unavailable errors are TMDB-edge hiccups — same class
                    # as the transport errors below. They spike when the watchlist
                    # fires a burst of parallel /watch/providers fetches and TMDB's
                    # CDN briefly 502s; that is NOT "TMDB is down", so don't trip the
                    # breaker (tripping it made one bad film blank out providers for
                    # the whole list via the cached-fallback path).
                    logger.warning(f"TMDB transient gateway error {e.response.status_code} on {endpoint} — not tripping breaker")
                elif e.response.status_code >= 500:
                     # Genuine server error (500/etc.) - Trip Circuit Breaker
                     self._record_failure()
                return None
            except json.JSONDecodeError as e:
                logger.error(f"JSON Parse Error: {e}")
                return None
            except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError) as e:
                # Transient transport errors — don't trip the circuit breaker.
                # These are network hiccups (esp. with HTTP/2), not "TMDB is down".
                logger.warning(f"TMDB transient transport error ({type(e).__name__}) on {endpoint}: {e or '<no message>'}")
                return None
            except Exception as e:
                logger.error(f"TMDB request failed ({type(e).__name__}) on {endpoint}: {e or '<no message>'}")
                self._record_failure()
                return None

    def _record_failure(self):
        """Record a failure and potentially trip the circuit breaker"""
        current_time = asyncio.get_running_loop().time()
        self.cb_failure_count += 1
        self.cb_last_failure_time = current_time
        
        if self.cb_failure_count >= self.cb_threshold:
            if self.cb_state != "OPEN":
                self.cb_state = "OPEN"
                logger.critical("CIRCUIT OPEN: TMDB API is unresponsive. Falling back to cached data.")
    
    async def search_movie(
        self, title: str, year: Optional[int] = None, *, strict: bool = False
    ) -> Optional[Dict]:
        """
        Search for a movie by title and optional year; `pick_search_result` decides.
        `strict=True` for the import paths (ZIP, RSS, reconcile): no title match, no film.
        Security: Input sanitization via URL encoding
        """
        # Security: Sanitize title (httpx handles URL encoding)
        title = title.strip()[:500]  # Limit length

        # Se cachea la lista entera y se elige después: la clave vieja
        # (`tmdb:search:`) guardaba sólo `results[0]`, y caduca sola en 7 días.
        cache_key = f"tmdb:search:v2:{title}:{year or 'any'}"
        r = await self._get_redis()

        cached = await r.get(cache_key)
        if cached:
            logger.debug(f"Cache hit for movie search: {title}")
            results = json.loads(cached)
        else:
            params = {"query": title, "include_adult": "false"}
            if year:
                params["year"] = year
            data = await self._make_request("/search/movie", params)
            results = (data or {}).get("results") or []
            if results:
                await r.setex(cache_key, timedelta(days=7), json.dumps(results))

        picked = pick_search_result(results, title, year, strict=strict)
        if picked is None and strict and year is not None:
            any_key = f"tmdb:search:v2:{title}:any"
            cached_any = await r.get(any_key)
            if cached_any:
                results_any = json.loads(cached_any)
            else:
                data_any = await self._make_request("/search/movie", {"query": title, "include_adult": "false"})
                results_any = (data_any or {}).get("results") or []
                if results_any:
                    await r.setex(any_key, timedelta(days=7), json.dumps(results_any))
            picked = pick_search_result(results_any, title, year, strict=True)
            results = results_any or results
        if results and picked is None:
            logger.warning(
                f"No TMDB result titled '{title}' ({year}); first was "
                f"'{results[0].get('title')}' ({_year_of(results[0])}) — left unmatched"
            )
        return picked
    
    async def get_person(self, name: str, lang: str = "en") -> Optional[Dict]:
        """Foto y biografía de una persona por nombre, o None.

        Dos llamadas porque TMDB las separa: `/search/person` da el id y la foto,
        `/person/{id}` la biografía. Se cachea 30 días — una biografía cambia
        menos que una película, y esto sólo se pide al abrir una ficha.

        La bio se pide en el idioma pedido y cae a inglés si TMDB la devuelve
        vacía, que pasa a menudo: medido 2026-08-04, existe en español para 5 de
        5 directores probados, pero algunas son un muñón (Spielberg: 281 caracteres
        frente a 3390 en inglés). Un muñón real se prefiere igualmente a un texto
        que el lector no entiende; sólo el vacío justifica el salto.

        Devuelve None en silencio si no hay coincidencia: una ficha de director
        sin foto sigue siendo una ficha útil, y la filmografía sale de nuestra
        base de datos, no de aquí.
        """
        name = (name or "").strip()[:200]
        if not name:
            return None

        # El idioma va en la clave: sin él, el primer lector en español dejaría
        # su bio cacheada 30 días para todos los que vengan en inglés.
        cache_key = f"tmdb:person:{lang}:{name.lower()}"
        r = await self._get_redis()
        cached = await r.get(cache_key)
        if cached:
            return json.loads(cached)

        found = await self._make_request("/search/person", {"query": name, "include_adult": "false"})
        results = (found or {}).get("results") or []
        # Coincidencia EXACTA de nombre: buscar "Anderson" devuelve una lista larga
        # y quedarse con el primero pondría la foto de otra persona en la ficha,
        # que es peor que no poner ninguna.
        match = next((p for p in results if (p.get("name") or "").lower() == name.lower()), None)
        if not match:
            return None

        params = {"language": TMDB_LANGS[lang]} if lang in TMDB_LANGS else {}
        detail = await self._make_request(f"/person/{match['id']}", params) or {}
        bio = (detail.get("biography") or "").strip()
        if not bio and params:
            fallback = await self._make_request(f"/person/{match['id']}", {}) or {}
            bio = (fallback.get("biography") or "").strip()
        person = {
            "tmdb_id": match["id"],
            "name": match.get("name") or name,
            "profile_path": match.get("profile_path"),
            "biography": bio or None,
            "birthday": detail.get("birthday"),
            "place_of_birth": detail.get("place_of_birth"),
        }
        await r.setex(cache_key, timedelta(days=30), json.dumps(person))
        return person

    async def get_movie_details(self, tmdb_id: int, force_refresh: bool = False) -> Optional[Dict]:
        """
        Get detailed movie information
        Cache: 7 days
        """
        cache_key = f"tmdb:movie:v2:{tmdb_id}"
        r = await self._get_redis()
        
        if not force_refresh:
            cached = await r.get(cache_key)
            if cached:
                logger.debug(f"Cache hit for movie {tmdb_id}")
                return json.loads(cached)
        
        # Phase 13 + Bloque B: Fetch keywords, credits, translations, providers, release_dates, videos in 1 call
        params = {"append_to_response": "keywords,credits,translations,watch/providers,release_dates,videos"}
        data = await self._make_request(f"/movie/{tmdb_id}", params=params)
        
        if data:
            # Process keywords into flat list
            if "keywords" in data and "keywords" in data["keywords"]:
                data["keywords_flat"] = [k["name"] for k in data["keywords"]["keywords"]]
            else:
                data["keywords_flat"] = []
                
            # Process Directors from credits
            data["directors"] = []
            if "credits" in data and "crew" in data["credits"]:
                data["directors"] = [
                    member["name"] 
                    for member in data["credits"]["crew"] 
                    if member.get("job") == "Director"
                ]
            
            ext = extract_extended_tmdb_metadata(data)
            data["cast"] = ext["cast"]
            data["production_companies_flat"] = ext["production_companies"]
            data["writers"] = ext["writers"]
            data["composers"] = ext["composers"]
            data["cinematographers"] = ext["cinematographers"]
            data["budget_clean"] = ext["budget"]
            data["revenue_clean"] = ext["revenue"]
            data["videos_clean"] = ext["videos"]

            # Phase 12: Fetch Spanish metadata (Parsed from appended translations)
            title_es = None
            overview_es = None
            
            usable_overviews: Dict[str, str] = {}

            if "translations" in data and "translations" in data["translations"]:
                for t in data["translations"]["translations"]:
                    t_data = t.get("data", {}) or {}
                    t_overview = (t_data.get("overview") or "").strip()
                    if len(t_overview) >= MIN_OVERVIEW_CHARS:
                        usable_overviews[t.get("iso_639_1")] = t_overview
                    if t.get("iso_639_1") == "es":
                        title_es = t_data.get("title")
                        overview_es = t_data.get("overview")

            # Use English as fallback for comparison to avoid redundant updates if identical
            if title_es and title_es != data.get("title"):
                data["title_es"] = title_es
            if overview_es and overview_es != data.get("overview"):
                data["overview_es"] = overview_es

            # TMDB serves en-US by default, and plenty of non-English films have no English
            # synopsis at all — 47 of the 76 unenrichable films in the catalogue had one
            # waiting in the translations we were ALREADY downloading here (measured
            # 2026-08-06). Left empty, the film is refused by the enricher and never enters
            # gated recommendations. Original language first, then Spanish, then whatever
            # exists: the enricher emits English prose regardless of the source language.
            if len((data.get("overview") or "").strip()) < MIN_OVERVIEW_CHARS:
                code, text = pick_fallback_overview(data.get("original_language"), usable_overviews)
                if text:
                    data["overview"] = text
                    logger.info(
                        f"No en-US synopsis for tmdb_id={tmdb_id}; using '{code}' translation"
                    )

            # Extract Watch Providers (Raw, to be processed by service)
            # We don't process them here to keep client focused on fetching, 
            # but we ensure the key exists for the consumer.
            if "watch/providers" in data and "results" in data["watch/providers"]:
                data["providers_data"] = data["watch/providers"]["results"]

            await r.setex(cache_key, timedelta(days=7), json.dumps(data))
        
        return data
    
    async def get_movie_recommendations(self, tmdb_id: int, page: int = 1) -> List[Dict]:
        """Fetch TMDB collaborative-filtering recommendations (3-day cache)."""
        async def _fetch():
            data = await self._make_request(f"/movie/{tmdb_id}/recommendations", {"page": page})
            return data["results"] if data and data.get("results") else None

        return await self._cached_fetch(
            f"tmdb:recommendations:{tmdb_id}:{page}", timedelta(days=3), _fetch, default=[]
        )

    async def get_watch_providers(self, tmdb_id: int, country: str = "ES") -> Optional[Dict]:
        """Fetch JustWatch streaming availability via TMDB (24h cache)."""
        if not country or len(country) != 2 or not country.isalpha():
            country = "ES"
        country = country.upper()

        async def _fetch():
            data = await self._make_request(f"/movie/{tmdb_id}/watch/providers")
            # Missing reply -> None (uncached); empty `"results": {}` -> `{}` (cached as nowhere).
            return None if data is None or "results" not in data else data["results"].get(country, {})

        return await self._cached_fetch(f"tmdb:providers:{tmdb_id}:{country}", timedelta(hours=24), _fetch)

    async def get_movie_keywords(self, tmdb_id: int) -> List[str]:
        """Fetch up to 10 TMDB keywords for enhanced embeddings (7-day cache)."""
        async def _fetch():
            data = await self._make_request(f"/movie/{tmdb_id}/keywords")
            return [kw["name"] for kw in data["keywords"][:10]] if data and data.get("keywords") else None

        return await self._cached_fetch(f"tmdb:keywords:{tmdb_id}", timedelta(days=7), _fetch, default=[])
    
    async def get_release_dates(self, tmdb_id: int) -> dict:
        """
        Fetch release dates by country from TMDB.
        Returns dict with 'us', 'es', 'ww' keys (theatrical releases only, type=3).
        """
        data = await self._make_request(f"/movie/{tmdb_id}/release_dates")
        if not data:
            return {}

        result = {}
        for country_result in data.get("results", []):
            iso = country_result.get("iso_3166_1", "").upper()
            if iso not in ("US", "ES"):
                continue
            for release in country_result.get("release_dates", []):
                if release.get("type") == 3:  # theatrical only
                    date_str = release.get("release_date", "")[:10]
                    if date_str:
                        if iso == "US":
                            result["us"] = date_str
                        elif iso == "ES":
                            result["es"] = date_str

        return result

    async def get_collection(self, collection_id: int) -> Optional[Dict]:
        """Fetch all films in a TMDB collection (saga, 7-day cache)."""
        return await self._cached_fetch(
            f"tmdb:collection:{collection_id}",
            timedelta(days=7),
            lambda: self._make_request(f"/collection/{collection_id}"),
        )

    async def discover_movies(
        self,
        with_genres: Optional[List[int]] = None,
        without_genres: Optional[List[int]] = None,
        year_min: Optional[int] = None,
        year_max: Optional[int] = None,
        vote_average_min: Optional[float] = None,
        vote_average_max: Optional[float] = None,
        vote_count_min: Optional[int] = 100,  # Filter out obscure movies
        with_runtime_min: Optional[int] = None,
        with_runtime_max: Optional[int] = None,
        sort_by: str = "vote_average.desc",
        page: int = 1,
        primary_release_date_gte: Optional[str] = None,
        primary_release_date_lte: Optional[str] = None,
        with_original_language: Optional[str] = None,
        with_companies: Optional[str] = None,
        region: Optional[str] = None,
        with_release_type: Optional[str] = None,
        release_date_gte: Optional[str] = None,
        release_date_lte: Optional[str] = None,
    ) -> List[Dict]:
        """
        Discover movies using TMDB's Discover API.
        Returns movies from the global TMDB database based on filters.

        `region` + `release_date.*` filtran por la fecha de estreno EN ESE PAÍS, no por
        `primary_release_date`, que es la mundial. La diferencia no es sutil: una película
        extranjera que llega a los cines españoles hoy puede tener su fecha primaria 8-16
        meses atrás (Jumbo 2025-03-31 → cines ES 2026-07-24), así que una ventana de 90
        días sobre la primaria no la ve nunca. `with_release_type=3` = estreno en cine.
        """
        params = {
            "api_key": self.api_key,
            "language": "en-US",
            "sort_by": sort_by,
            "page": page,
        }
        if vote_count_min is not None:
            params["vote_count.gte"] = vote_count_min
        
        if with_genres:
            params["with_genres"] = ",".join(map(str, with_genres))
        if without_genres:
            params["without_genres"] = ",".join(map(str, without_genres))
        if year_min:
            params["primary_release_date.gte"] = f"{year_min}-01-01"
        if year_max:
            params["primary_release_date.lte"] = f"{year_max}-12-31"
        if region:
            params["region"] = region
        if with_release_type:
            params["with_release_type"] = with_release_type
        if release_date_gte:
            params["release_date.gte"] = release_date_gte
        if release_date_lte:
            params["release_date.lte"] = release_date_lte
        if vote_average_min:
            params["vote_average.gte"] = vote_average_min
        if vote_average_max:
            params["vote_average.lte"] = vote_average_max
        if with_runtime_min:
            params["with_runtime.gte"] = with_runtime_min
        if with_runtime_max:
            params["with_runtime.lte"] = with_runtime_max
        if primary_release_date_gte:
            params["primary_release_date.gte"] = primary_release_date_gte
        if primary_release_date_lte:
            params["primary_release_date.lte"] = primary_release_date_lte
        if with_original_language:
            params["with_original_language"] = with_original_language
        if with_companies:
            params["with_companies"] = with_companies

        try:
            # Optimized: Use the shared _make_request which uses the connection pool
            # instead of spinning up a new client.
            data = await self._make_request("/discover/movie", params=params)
            return data.get("results", []) if data else []
        except Exception as e:
            logger.error(f"TMDB discover failed: {e}")
            return []
    
    async def aclose(self):
        """Canonical alias for close() (full Redis + httpx cleanup)."""
        await self.close()
        logger.info("TMDB client closed")
