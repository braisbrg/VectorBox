"""TMDB API client with Redis caching, token-slot pacing, and circuit breaker."""
import asyncio
import json
import logging
import os
import random
import re
import unicodedata
from datetime import timedelta
from typing import Dict, List, Optional

import httpx
import redis.asyncio as redis
from dotenv import load_dotenv

from services.cache_service import cache_get, cache_set
from services.cinematic_enricher import MIN_OVERVIEW_CHARS

load_dotenv()
logger = logging.getLogger(__name__)

TMDB_LANGS = {"es": "es-ES"}
_YOUTUBE_KEY_RE = re.compile(r"^[A-Za-z0-9_-]{6,32}$")
_WRITER_JOBS = ("Screenplay", "Writer", "Story")
_ALLOWED_VIDEO_TYPES = ("Trailer", "Teaser")


def _dedupe_strs(items, limit: int) -> List[str]:
    seen: set[str] = set()
    out: list[str] = []
    for raw in items or ():
        s = str((raw.get("name") if isinstance(raw, dict) else raw) or "").strip()
        if s and s not in seen:
            seen.add(s)
            out.append(s)
            if len(out) >= limit:
                break
    return out


def _positive_int(val) -> Optional[int]:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    return int(val) if int(val) > 0 else None


def extract_extended_tmdb_metadata(data: Optional[dict]) -> dict:
    """Extract normalized studios, crew, top-8 cast, budget/revenue, and top-3 YouTube videos."""
    d = data or {}
    credits = d.get("credits") or {}
    crew = credits.get("crew") or []

    raw_cast = credits.get("cast")
    if isinstance(raw_cast, list) and raw_cast:
        cast = _dedupe_strs(sorted(raw_cast, key=lambda x: x.get("order", 999) if isinstance(x, dict) else 999), 8)
    else:
        cast = _dedupe_strs(d.get("cast"), 8)

    raw_companies = d.get("production_companies")
    production_companies = _dedupe_strs(d.get("production_companies_flat") if raw_companies is None else raw_companies, 10)
    writers = _dedupe_strs(
        [m.get("name") for job in _WRITER_JOBS for m in crew if isinstance(m, dict) and m.get("job") == job], 5
    ) or _dedupe_strs(d.get("writers"), 5)
    prim_comp = [m.get("name") for m in crew if isinstance(m, dict) and m.get("job") == "Original Music Composer"]
    composers = _dedupe_strs(
        prim_comp or [m.get("name") for m in crew if isinstance(m, dict) and m.get("job") == "Music"], 3
    ) or _dedupe_strs(d.get("composers"), 3)
    cinematographers = _dedupe_strs(
        [m.get("name") for m in crew if isinstance(m, dict) and m.get("job") == "Director of Photography"], 3
    ) or _dedupe_strs(d.get("cinematographers"), 3)

    raw_videos_block = d.get("videos")
    raw_videos = (
        raw_videos_block.get("results") or [] if isinstance(raw_videos_block, dict)
        else raw_videos_block if isinstance(raw_videos_block, list)
        else d.get("videos_clean") or []
    )
    candidates = []
    for v in raw_videos:
        if not isinstance(v, dict) or v.get("site", "YouTube") != "YouTube" or v.get("type") not in _ALLOWED_VIDEO_TYPES:
            continue
        key = (v.get("key") or "").strip()
        if not _YOUTUBE_KEY_RE.fullmatch(key):
            continue
        candidates.append({
            "key": key,
            "name": (v.get("name") or "").strip()[:200],
            "type": v["type"],
            "official": bool(v.get("official", False)),
            "lang": (v.get("iso_639_1") or v.get("lang") or "en").strip().lower() or "en",
            "_pub": str(v.get("published_at") or ""),
        })
    candidates.sort(key=lambda x: x["_pub"], reverse=True)
    candidates.sort(key=lambda x: (not x["official"], 0 if x["type"] == "Trailer" else 1, 0 if x["lang"] == "en" else (1 if x["lang"] == "es" else 2)))

    videos, seen_keys = [], set()
    for c in candidates:
        if c["key"] not in seen_keys:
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
        "budget": _positive_int(d.get("budget")) or _positive_int(d.get("budget_clean")),
        "revenue": _positive_int(d.get("revenue")) or _positive_int(d.get("revenue_clean")),
        "videos": videos,
    }


def pick_primary_trailer_key(videos: Optional[List[dict]]) -> Optional[str]:
    """Return the primary validated YouTube key from curated `videos`, or None."""
    if isinstance(videos, list) and videos and isinstance(videos[0], dict):
        key = (videos[0].get("key") or "").strip()
        if _YOUTUBE_KEY_RE.fullmatch(key):
            return key
    return None


def pick_fallback_overview(original_language: Optional[str], usable_overviews: Dict[str, str]) -> tuple[Optional[str], Optional[str]]:
    """Choose a non-English synopsis when TMDB lacks an en-US overview."""
    for code in (original_language, "es", *usable_overviews):
        if code and code in usable_overviews:
            return code, usable_overviews[code]
    return None, None


def spanish_texts(data: Dict) -> tuple[Optional[str], Optional[str], Optional[str]]:
    """Title, synopsis and tagline for Spain; another country's only if Spain has none.

    TMDB leaves the title blank where Spain keeps the original one (Pulp Fiction, Amores perros).
    """
    rows = {
        t.get("iso_3166_1"): t.get("data") or {}
        for t in (data.get("translations") or {}).get("translations", []) if t.get("iso_639_1") == "es"
    }
    original = data.get("original_title") or ""
    readable = all(c < "\u0250" for c in original if c.isalpha())  # not 千と千尋の神隠し
    keeps_original = readable and ("ES" in rows or data.get("original_language") == "es")
    ordered = [rows.pop("ES", {}), *rows.values()]
    title = ordered[0].get("title") or (original if keeps_original else None)
    return (
        title or next((d["title"] for d in ordered if d.get("title")), None),
        next((d["overview"] for d in ordered if d.get("overview")), None),
        next((d["tagline"] for d in ordered if d.get("tagline")), None),
    )


def _norm_title(title: Optional[str]) -> str:
    t = unicodedata.normalize("NFKD", title or "").encode("ascii", "ignore").decode().lower()
    return " ".join(re.sub(r"[^a-z0-9]+", " ", t.replace("&", " and ")).split())


def _year_of(result: Dict) -> Optional[int]:
    rd = (result.get("release_date") or "")[:4]
    return int(rd) if rd.isdigit() else None


def pick_search_result(results: List[Dict], title: str, year: Optional[int] = None, *, strict: bool = False) -> Optional[Dict]:
    """Select the matching TMDB search result; `strict=True` rejects ambiguous or mismatched titles."""
    if not results:
        return None
    want = _norm_title(title)
    exact = [r for r in results if want and want in (_norm_title(r.get("title")), _norm_title(r.get("original_title")))]
    if exact:
        dist = lambda r: 0 if year is None else (abs(_year_of(r) - year) if _year_of(r) else 99)
        best = min(exact, key=dist)
        if strict and (sum(dist(r) == dist(best) for r in exact) > 1 or (year is not None and _year_of(best) is None)):
            return None
        if year is None or _year_of(best) is None or dist(best) <= 1:
            return best
    return None if strict else results[0]


class TMDBClient:
    """TMDB API wrapper with Redis caching, rate limiting, and circuit breaker."""

    RATE_LIMIT_DELAY = 0.05

    def __init__(self, client: Optional[httpx.AsyncClient] = None):
        self.api_key = os.getenv("TMDB_API_KEY")
        self.read_token = os.getenv("TMDB_READ_TOKEN")
        self.redis_url = os.getenv("REDIS_URL", "redis://localhost:6379")
        self.redis_client: Optional[redis.Redis] = None
        self.last_request_time = 0
        self._next_request_time = 0.0
        self._semaphore = asyncio.Semaphore(10)
        self.cb_state = "CLOSED"
        self.cb_failure_count = 0
        self.cb_threshold = 3
        self.cb_reset_timeout = 60
        self.cb_last_failure_time = 0
        self.base_url = "https://api.themoviedb.org/3"
        self.headers = {"accept": "application/json", "User-Agent": "VectorBox/1.0"}
        if self.read_token:
            self.headers["Authorization"] = f"Bearer {self.read_token}"
        elif not self.api_key:
            logger.warning("No TMDB API Key or Read Token found in environment!")
        self._external_client = client
        self.client = client or httpx.AsyncClient(
            base_url=self.base_url,
            headers=self.headers,
            limits=httpx.Limits(max_keepalive_connections=20, max_connections=40),
            timeout=httpx.Timeout(20.0, connect=5.0),
            http2=True,
            verify=True,
        )
        self._lock = asyncio.Lock()

    async def close(self):
        """Detach shared Redis handle and close owned httpx pool."""
        self.redis_client = None
        if not self._external_client and self.client:
            await self.client.aclose()

    async def aclose(self):
        """Canonical alias for close() (full Redis + httpx cleanup)."""
        await self.close()

    async def _get_redis(self) -> redis.Redis:
        if not self.redis_client:
            from services.cache_service import get_shared_redis
            self.redis_client = get_shared_redis(self.redis_url)
        return self.redis_client

    async def _cached_fetch(self, cache_key: str, ttl: timedelta, fetch_fn, *, default=None, force_refresh: bool = False):
        r = await self._get_redis()
        if not force_refresh and (cached := await cache_get(r, cache_key)):
            return json.loads(cached)
        value = await fetch_fn()
        if value is not None:
            if force_refresh:
                # The bulk refresh persists to Postgres: storing 16k films here evicted the feed cache.
                await r.delete(cache_key)
            else:
                await cache_set(r, cache_key, ttl, json.dumps(value))
            return value
        return default

    async def _rate_limit(self):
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
        now = asyncio.get_running_loop().time()
        if self.cb_state == "OPEN":
            if now - self.cb_last_failure_time > self.cb_reset_timeout:
                self.cb_state = "HALF-OPEN"
            else:
                logger.warning(f"TMDB Circuit Breaker OPEN, failing fast for {endpoint}")
                return None
        await self._rate_limit()
        for attempt in range(3):
            try:
                async with self._semaphore:
                    response = await self.client.get(endpoint, params=params)
                if response.status_code == 429:
                    await asyncio.sleep(1.0 * (2 ** attempt) + random.uniform(0, 0.5))
                    continue
                response.raise_for_status()
                self.cb_state, self.cb_failure_count = "CLOSED", 0
                return json.loads(response.content)
            except httpx.HTTPStatusError as e:
                logger.error(f"TMDB API error {e.response.status_code}: {endpoint}")
                if e.response.status_code >= 500 and e.response.status_code not in (502, 503, 504):
                    self._record_failure()
                return None
            except (json.JSONDecodeError, httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError) as e:
                logger.warning(f"TMDB transient error ({type(e).__name__}) on {endpoint}")
                return None
            except Exception as e:
                logger.error(f"TMDB request failed ({type(e).__name__}) on {endpoint}: {e}")
                self._record_failure()
                return None
        return None

    def _record_failure(self):
        self.cb_failure_count += 1
        self.cb_last_failure_time = asyncio.get_running_loop().time()
        if self.cb_failure_count >= self.cb_threshold and self.cb_state != "OPEN":
            self.cb_state = "OPEN"
            logger.critical("CIRCUIT OPEN: TMDB API is unresponsive.")

    async def search_movies_raw(self, query: str, *, include_adult: bool = False) -> List[Dict]:
        """Cached TMDB /search/movie results for autocomplete and exact-title lookups."""
        q = (query or "").strip()[:500]
        if not q:
            return []
        params = {"query": q, "include_adult": "true" if include_adult else "false"}
        key = f"tmdb:search_raw:v1:{int(include_adult)}:{q.lower()}"

        async def _fetch():
            data = await self._make_request("/search/movie", params)
            return None if data is None else (data.get("results") or [])

        return await self._cached_fetch(key, timedelta(days=7), _fetch, default=[])

    async def search_movie(self, title: str, year: Optional[int] = None, *, strict: bool = False) -> Optional[Dict]:
        title = title.strip()[:500]

        async def _fetch(yr):
            params = {"query": title, "include_adult": "false", **({"year": yr} if yr else {})}
            res = ((await self._make_request("/search/movie", params)) or {}).get("results") or []
            return res or None

        results = await self._cached_fetch(f"tmdb:search:v2:{title}:{year or 'any'}", timedelta(days=7), lambda: _fetch(year), default=[])
        picked = pick_search_result(results, title, year, strict=strict)
        if picked is None and strict and year is not None:
            results_any = await self._cached_fetch(f"tmdb:search:v2:{title}:any", timedelta(days=7), lambda: _fetch(None), default=[])
            picked = pick_search_result(results_any, title, year, strict=True)
            results = results_any or results
        if results and picked is None:
            logger.warning(f"No TMDB match for '{title}' ({year}); first was '{results[0].get('title')}'")
        return picked

    async def get_person(self, name: str, lang: str = "en", role: str = "director", films=()) -> Optional[Dict]:
        """Who has that exact name; of several namesakes, the one credited in most of `films` (TMDB ids)."""
        name = (name or "").strip()[:200]
        if not name:
            return None

        async def _fetch():
            results = ((await self._make_request("/search/person", {"query": name, "include_adult": "false"})) or {}).get("results") or []
            params = {"language": TMDB_LANGS[lang]} if lang in TMDB_LANGS else {}
            match, detail, credits = None, {}, set()
            for person in [p for p in results if (p.get("name") or "").lower() == name.lower()][:5]:
                found = await self._make_request(f"/person/{person['id']}", {**params, "append_to_response": "external_ids,movie_credits"}) or {}
                theirs = {c["id"] for kind in ("cast", "crew") for c in (found.get("movie_credits") or {}).get(kind) or []}
                if match is None or len(theirs & set(films)) > len(credits & set(films)):
                    match, detail, credits = person, found, theirs
            if not match:
                return None
            bio = (detail.get("biography") or "").strip()
            if not bio and params:
                bio = ((await self._make_request(f"/person/{match['id']}", {}) or {}).get("biography") or "").strip()
            return {
                "tmdb_id": match["id"], "name": match.get("name") or name,
                "profile_path": match.get("profile_path"), "biography": bio or None,
                "birthday": detail.get("birthday"), "deathday": detail.get("deathday"), "place_of_birth": detail.get("place_of_birth"),
                "credits": sorted(credits),
                "wikidata_id": (detail.get("external_ids") or {}).get("wikidata_id") or None,
            }

        return await self._cached_fetch(f"tmdb:person:v3:{lang}:{role}:{name.lower()}", timedelta(days=30), _fetch)

    async def get_movie_details(self, tmdb_id: int, force_refresh: bool = False) -> Optional[Dict]:
        """Film details with the flat fields callers read; the raw TMDB blocks are dropped (33 KB -> 5 KB cached)."""
        async def _fetch():
            data = await self._make_request(
                f"/movie/{tmdb_id}",
                params={"append_to_response": "keywords,credits,translations,watch/providers,release_dates,videos"},
            )
            if not data:
                return None
            data["keywords_flat"] = [k["name"] for k in (data.get("keywords") or {}).get("keywords", [])]
            data["directors"] = [m["name"] for m in (data.get("credits") or {}).get("crew", []) if m.get("job") == "Director"]
            ext = extract_extended_tmdb_metadata(data)
            for k, src in (
                ("cast", "cast"), ("production_companies_flat", "production_companies"),
                ("writers", "writers"), ("composers", "composers"), ("cinematographers", "cinematographers"),
                ("budget_clean", "budget"), ("revenue_clean", "revenue"), ("videos_clean", "videos"),
            ):
                data[k] = ext[src]

            usable_overviews: Dict[str, str] = {}
            for t in (data.get("translations") or {}).get("translations", []):
                td = t.get("data") or {}
                ov = (td.get("overview") or "").strip()
                if len(ov) >= MIN_OVERVIEW_CHARS:
                    usable_overviews[t.get("iso_639_1")] = ov
            title_es, overview_es, data["tagline_es"] = spanish_texts(data)
            if title_es:  # None: known to be the same, so a refresh clears the old one
                data["title_es"] = title_es if title_es != data.get("title") else None
            if overview_es and overview_es != data.get("overview"):
                data["overview_es"] = overview_es
            if len((data.get("overview") or "").strip()) < MIN_OVERVIEW_CHARS:
                _, text = pick_fallback_overview(data.get("original_language"), usable_overviews)
                if text:
                    data["overview"] = text
            if "results" in (data.get("watch/providers") or {}):
                data["providers_data"] = {
                    country: {
                        kind: [{k: p.get(k) for k in ("provider_id", "provider_name")} for p in block[kind]]
                        for kind in ("flatrate", "free") if block.get(kind)
                    }
                    for country, block in data["watch/providers"]["results"].items()
                }
            for raw_block in ("credits", "keywords", "translations", "videos", "watch/providers"):
                data.pop(raw_block, None)
            return data

        return await self._cached_fetch(f"tmdb:movie:v4:{tmdb_id}", timedelta(days=7), _fetch, force_refresh=force_refresh)

    async def get_movie_recommendations(self, tmdb_id: int, page: int = 1) -> List[Dict]:
        async def _fetch():
            data = await self._make_request(f"/movie/{tmdb_id}/recommendations", {"page": page})
            return data["results"] if data and data.get("results") else None
        return await self._cached_fetch(f"tmdb:recommendations:{tmdb_id}:{page}", timedelta(days=3), _fetch, default=[])

    async def get_watch_providers(self, tmdb_id: int, country: str = "ES") -> Optional[Dict]:
        country = country.upper() if country and len(country) == 2 and country.isalpha() else "ES"
        async def _fetch():
            data = await self._make_request(f"/movie/{tmdb_id}/watch/providers")
            return None if data is None or "results" not in data else data["results"].get(country, {})
        return await self._cached_fetch(f"tmdb:providers:{tmdb_id}:{country}", timedelta(hours=24), _fetch)

    async def get_movie_keywords(self, tmdb_id: int) -> List[str]:
        async def _fetch():
            data = await self._make_request(f"/movie/{tmdb_id}/keywords")
            return [kw["name"] for kw in data["keywords"][:10]] if data and data.get("keywords") else None
        return await self._cached_fetch(f"tmdb:keywords:{tmdb_id}", timedelta(days=7), _fetch, default=[])

    async def get_release_dates(self, tmdb_id: int) -> dict:
        data = await self._make_request(f"/movie/{tmdb_id}/release_dates")
        if not data:
            return {}
        result = {}
        for cr in data.get("results", []):
            iso = (cr.get("iso_3166_1") or "").upper()
            if iso not in ("US", "ES"):
                continue
            for rel in cr.get("release_dates", []):
                if rel.get("type") == 3 and (date_str := rel.get("release_date", "")[:10]):
                    result[iso.lower()] = date_str
        return result

    async def get_collection(self, collection_id: int) -> Optional[Dict]:
        return await self._cached_fetch(
            f"tmdb:collection:{collection_id}", timedelta(days=7), lambda: self._make_request(f"/collection/{collection_id}")
        )

    async def discover_movies(
        self,
        with_genres: Optional[List[int]] = None,
        without_genres: Optional[List[int]] = None,
        year_min: Optional[int] = None,
        year_max: Optional[int] = None,
        vote_average_min: Optional[float] = None,
        vote_average_max: Optional[float] = None,
        vote_count_min: Optional[int] = 100,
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
        params = {"api_key": self.api_key, "language": "en-US", "sort_by": sort_by, "page": page}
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
        for val, param_key in (
            (region, "region"), (with_release_type, "with_release_type"),
            (release_date_gte, "release_date.gte"), (release_date_lte, "release_date.lte"),
            (vote_average_min, "vote_average.gte"), (vote_average_max, "vote_average.lte"),
            (with_runtime_min, "with_runtime.gte"), (with_runtime_max, "with_runtime.lte"),
            (primary_release_date_gte, "primary_release_date.gte"), (primary_release_date_lte, "primary_release_date.lte"),
            (with_original_language, "with_original_language"), (with_companies, "with_companies"),
        ):
            if val is not None and val != "":
                params[param_key] = val
        try:
            data = await self._make_request("/discover/movie", params=params)
            return data.get("results", []) if data else []
        except Exception as e:
            logger.error(f"TMDB discover failed: {e}")
            return []
