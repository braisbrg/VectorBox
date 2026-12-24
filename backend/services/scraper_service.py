import asyncio
import logging
import os
import random
import re
import time
from datetime import datetime
from typing import Dict, List, Optional
from urllib.parse import urlparse

import redis.asyncio as aioredis
from bs4 import BeautifulSoup
from sqlalchemy import or_, select

from models.database import Movie
from services.letterboxd_slug_cache import get_cached_tmdb_id, set_cached_tmdb_id
from services.tmdb_client import _norm_title

logger = logging.getLogger(__name__)


# Realistic browser headers. Cloudflare also fingerprints TLS — the
# `curl_cffi` impersonation in `_fetch_with_curl_cffi` is what actually
# bypasses the JS challenge; these headers just keep the L7 surface boring.
LETTERBOXD_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Accept-Encoding": "gzip, deflate, br",
}

# Letterboxd publishes no rate limit: one request a second, with jitter, for everybody together.
LETTERBOXD_MIN_DELAY_S = 1.0
_BACKOFF_STATUS = {429, 403, 503}
MAX_REFUSALS = 5  # addresses refused in a row: a private profile alone gives three
REFUSED_PAUSE_S = 15 * 60


class _LetterboxdQueue:
    """One line for every request to letterboxd.com: syncs, ZIP imports, group guests and the weekly chart.

    Until 2026-12-24 each loop paced itself or did not, so ten people joining at once were ten
    crawlers, and a block was answered with three more tries for every film left.
    shortcut: the line lives in this process (compose runs one worker); with more, move it to Redis.
    """

    def __init__(self):
        self._line = asyncio.Lock()
        self._next_at = self._closed_until = 0.0
        self._refusals = 0

    async def turn(self) -> bool:
        """Wait for a turn; False while Letterboxd is refusing us."""
        async with self._line:
            if time.monotonic() < self._closed_until:
                return False
            await asyncio.sleep(max(0.0, self._next_at - time.monotonic()))
            # Jitter: anti-bot systems match on regularity, not on magnitude.
            self._next_at = time.monotonic() + LETTERBOXD_MIN_DELAY_S * random.uniform(0.8, 1.4)
            return True

    def answered(self, status: int) -> None:
        """Say how a request ended; enough refusals in a row close the line for a while."""
        self._refusals = self._refusals + 1 if status in _BACKOFF_STATUS else 0
        if self._refusals >= MAX_REFUSALS:
            self._refusals = 0
            self._closed_until = time.monotonic() + REFUSED_PAUSE_S
            logger.warning(f"[letterboxd] {MAX_REFUSALS} refusals in a row, asking nothing for {REFUSED_PAUSE_S // 60} min")


letterboxd_queue = _LetterboxdQueue()

# Slug year recovery: Letterboxd disambiguates same-title films by suffixing
# the slug with `-{year}` and, when multiple share that year too, an extra
# `-{n}` counter (e.g. `obsession-2025-2` = the second Obsession of 2025).
# This regex extracts the year ONLY when it appears as a 4-digit trailing
# segment within a plausible range, ignoring sequel suffixes like
# `the-devil-wears-prada-2` (single digit, not a year).
_SLUG_YEAR_RE = re.compile(r"-((?:19|20)\d{2})(?:-\d+)?$")
_SAFE_SLUG_RE = re.compile(r"^[a-zA-Z0-9-]+$")
_SAFE_SHORT_PATH_RE = re.compile(r"^/[A-Za-z0-9_-]+$")


def _year_from_slug(slug: str) -> Optional[int]:
    """Extract disambiguating 4-digit year suffix from a Letterboxd slug, or None."""
    m = _SLUG_YEAR_RE.search(slug) if slug else None
    if not m:
        return None
    y = int(m.group(1))
    return y if 1900 <= y <= 2099 else None


LETTERBOXD_POPULAR_AVAILABLE = True
LETTERBOXD_POPULAR_URL = "https://letterboxd.com/csi/films/films-browser-list/popular/this/week/?esiAllowFilters=true"


def _tmdb_id_from_film_html(html: str) -> Optional[int]:
    """Return TMDB movie ID from a Letterboxd film page, or None for non-films/series."""
    soup = BeautifulSoup(html, "html.parser")
    body = soup.find("body")
    raw = (body.get("data-tmdb-id") or "").strip() if body is not None else ""
    if raw.isdigit():
        return int(raw)
    link = soup.find("a", href=lambda href: href and "themoviedb.org/movie/" in href)
    if link:
        part = link["href"].split("themoviedb.org/movie/")[1].split("/")[0].split("?")[0]
        if part.isdigit():
            return int(part)
    return None


def _own_marks(node) -> dict:
    """The member's stars and heart, in a diary row or in a tile of their films."""
    stars = re.search(r"\brated-(\d+)\b", " ".join(c for s in node.select(".rating") for c in s["class"]))
    return {
        "rating": (int(stars.group(1)) / 2 or None) if stars else None,
        "is_liked": node.select_one(".icon-liked") is not None,
    }


class ScraperService:
    """All HTTP traffic to letterboxd.com lives here, routed through `_fetch_with_curl_cffi`."""

    def __init__(self):
        self.headers = LETTERBOXD_HEADERS
        self._redis_url = os.getenv("REDIS_URL", "redis://redis:6379")

    async def _get_redis(self) -> aioredis.Redis:
        from services.cache_service import get_shared_redis
        return get_shared_redis(self._redis_url)

    async def close(self) -> None:
        return None

    async def aclose(self) -> None:
        """Canonical full-cleanup alias — matches the other service clients."""
        await self.close()

    # ------------------------------------------------------------------
    # HTTP — single source of truth for every letterboxd.com request
    # ------------------------------------------------------------------
    async def _fetch_with_curl_cffi(
        self, url: str, referer: Optional[str] = None, ajax: bool = False, max_attempts: int = 3,
    ) -> Optional[str]:
        """Fetch a Letterboxd URL via Chrome TLS fingerprint with exponential backoff on 429/403/503."""
        headers = {**self.headers, **({"Referer": referer} if referer else {}), **({"X-Requested-With": "XMLHttpRequest"} if ajax else {})}
        try:
            from curl_cffi import requests as curl_requests
        except ImportError:
            logger.warning("curl_cffi not installed — cannot fetch letterboxd.com")
            return None
        async with curl_requests.AsyncSession() as session:
            for attempt in range(max_attempts):
                if not await letterboxd_queue.turn():
                    return None
                try:
                    resp = await session.get(url, headers=headers, impersonate="chrome120", timeout=15)
                except Exception as e:
                    if attempt + 1 >= max_attempts:
                        logger.warning(f"[scraper] curl_cffi exhausted for {url}: {e}")
                        return None
                    await asyncio.sleep(min(60.0, 2 ** attempt))
                    continue
                if resp.status_code in _BACKOFF_STATUS and attempt + 1 < max_attempts:
                    await asyncio.sleep(min(60.0, 2 ** attempt))
                    continue
                letterboxd_queue.answered(resp.status_code)
                if resp.status_code == 200:
                    return resp.text
                if resp.status_code == 404:
                    return None
                logger.warning(f"[scraper] {url} -> {resp.status_code}")
                return None
        return None

    # ------------------------------------------------------------------
    # Listing pages (watchlist + likes) — same HTML structure, one parser
    # ------------------------------------------------------------------
    async def _scrape_listing_page(self, username: str, path_suffix: str, page: int) -> tuple[list[dict], bool, "int | None"]:
        """Scrape one poster-list page -> (films, has_more, data_num_entries)."""
        base = f"https://letterboxd.com/{username}/{path_suffix}/"
        url = base if page == 1 else f"{base}page/{page}/"
        logger.info(f"Scraping {path_suffix} page {page} for {username}: {url}")

        html = await self._fetch_with_curl_cffi(url, referer=f"https://letterboxd.com/{username}/")
        if not html:
            return [], False, None

        soup = BeautifulSoup(html, "html.parser")
        poster_containers = soup.find_all("div", attrs={"data-component-class": "LazyPoster"})
        if not poster_containers:
            poster_containers = soup.find_all("li", class_="poster-container")

        films = self._parse_poster_containers(poster_containers)
        node = soup.find(attrs={"data-num-entries": True})
        total = None
        if node:
            try:
                total = int(node["data-num-entries"])
            except (ValueError, TypeError):
                total = None
        return films, bool(films), total

    async def scrape_user_likes(self, username: str) -> List[dict]:
        """The latest films a member liked: the first page holds 72."""
        films, _, _ = await self._scrape_listing_page(username, "likes/films", 1)
        return films

    async def _member_page(self, username: str, path: str) -> BeautifulSoup:
        """A page of a member's profile; empty when it did not come."""
        base = f"https://letterboxd.com/{username}/"
        return BeautifulSoup(await self._fetch_with_curl_cffi(f"{base}{path}", referer=base) or "", "html.parser")

    async def scrape_films(self, username: str, known_total: Optional[int], max_pages: int = 200) -> tuple[list[dict], Optional[int]]:
        """Every film marked as watched, logged in the diary or not -> (films, Letterboxd's total).

        Stops at the first page when the total is `known_total`: nothing was marked since.
        """
        films: list[dict] = []
        total = None
        for page in range(1, max_pages + 1):
            soup = await self._member_page(username, "films/" if page == 1 else f"films/page/{page}/")
            if page == 1:
                heading = soup.select_one("#content-nav h1 [title]")
                total = int(re.sub(r"\D", "", heading["title"]) or 0) if heading else None
                if total is not None and total == known_total:
                    break
            for tile in soup.select("li.griditem"):
                films += [{**f, **_own_marks(tile)} for f in self._parse_poster_containers(tile.select("div[data-item-slug]"))]
            if not soup.select_one("a.next"):
                break
        return films, total

    async def scrape_diary_page(self, username: str, page: int) -> tuple[list[dict], bool]:
        """One page of the public diary, newest first -> (viewings, has_more)."""
        soup = await self._member_page(username, "diary/" if page == 1 else f"diary/films/page/{page}/")
        viewings: list[dict] = []
        for row in soup.select("tr.diary-entry-row"):
            films = self._parse_poster_containers(row.select("div[data-item-slug]"))
            day = row.select_one("a.daydate")
            date = re.search(r"/for/(\d{4})/(\d{2})/(\d{2})/", day.get("href", "")) if day else None
            if not films or not date:
                continue
            again = row.select_one("td.js-td-rewatch")
            viewings.append({
                **films[0],
                **_own_marks(row),
                "watched_date": datetime(*map(int, date.groups())),
                "rewatch": again is not None and "icon-status-off" not in again["class"],
            })
        return viewings, soup.select_one("a.next") is not None

    def _parse_poster_containers(self, poster_containers) -> list[dict]:
        """Extract {film_slug, year, title} from modern or legacy poster containers."""
        films: list[dict] = []
        for container in poster_containers:
            if container.name == "div":
                slug_raw = container.get("data-item-slug")
                film_slug = slug_raw if (slug_raw and _SAFE_SLUG_RE.match(slug_raw)) else None
                if not film_slug:
                    continue
                film_name = container.get("data-item-name") or ""
                m = re.match(r"^(.*?)\s*\((\d{4})\)\s*$", film_name)
                title = (m.group(1).strip() if m else film_name.strip()) or None
                year = int(m.group(2)) if m else _year_from_slug(film_slug)
                films.append({"film_slug": film_slug, "year": year, "title": title})
            else:
                div_poster = container.find("div", class_="film-poster")
                slug_raw = div_poster.get("data-film-slug") if div_poster else None
                if not slug_raw or not _SAFE_SLUG_RE.match(slug_raw):
                    continue
                raw_year = div_poster.get("data-film-release-year")
                year = int(raw_year) if (raw_year and raw_year.isdigit()) else _year_from_slug(slug_raw)
                films.append({"film_slug": slug_raw, "year": year, "title": None})
        return films

    # ------------------------------------------------------------------
    # Single-film resolution (slug -> tmdb_id) with Redis cache
    # ------------------------------------------------------------------
    async def _resolve_cached_url(
        self,
        cache_key: str,
        url: str,
        *,
        warn_prefix: Optional[str] = None,
    ) -> Optional[int]:
        """Resolve a Letterboxd film URL/slug to a TMDB ID using the shared Redis cache."""
        r = await self._get_redis()
        cached = await get_cached_tmdb_id(cache_key, r)
        if isinstance(cached, int):
            return cached
        if cached == "MISS":
            return None

        html = await self._fetch_with_curl_cffi(url)
        if not html:
            return None  # transient failure — do not cache negative

        tmdb_id = _tmdb_id_from_film_html(html)
        if tmdb_id is None and warn_prefix:
            logger.warning(f"Could not find TMDB ID for {warn_prefix}")
        elif tmdb_id is not None and warn_prefix:
            logger.info(f"Resolved {warn_prefix} -> tmdb_id={tmdb_id}")
        await set_cached_tmdb_id(cache_key, tmdb_id, r)
        return tmdb_id

    async def _id_in_catalogue(self, slug: str, title: Optional[str], year: Optional[int]) -> Optional[int]:
        """The film as we already hold it, when its name leaves no doubt.

        A slug that is not the bare title carries a year or a number: Letterboxd's own mark that the
        name has a namesake, so its page is asked. Over the 956 slugs resolved by 2026-12-24 this
        answered 741, all right but a series that came without a year.
        """
        if not title or not year or _norm_title(title).replace(" ", "") != slug.replace("-", ""):
            return None
        from config import AsyncSessionLocal
        async with AsyncSessionLocal() as db:
            ids = (await db.execute(
                select(Movie.tmdb_id)
                .where(or_(Movie.title == title, Movie.original_title == title), Movie.year.between(year - 1, year + 1))
                .limit(2)
            )).scalars().all()
        return ids[0] if len(ids) == 1 else None

    async def get_tmdb_id(self, film_slug: str, title: Optional[str] = None, year: Optional[int] = None) -> Optional[int]:
        """Resolve a Letterboxd slug to a TMDB ID: the cache, our catalogue, and only then the film's page."""
        if not film_slug or not _SAFE_SLUG_RE.match(film_slug):
            return None
        r = await self._get_redis()
        if await get_cached_tmdb_id(film_slug, r) is None and (held := await self._id_in_catalogue(film_slug, title, year)):
            await set_cached_tmdb_id(film_slug, held, r)
            return held
        return await self._resolve_cached_url(
            film_slug,
            f"https://letterboxd.com/film/{film_slug}/",
            warn_prefix=film_slug,
        )

    async def resolve_film_url(self, url: str) -> Optional[int]:
        """Resolve any `/film/<slug>/` or `https://boxd.it/...` URL to a TMDB ID."""
        if not url:
            return None
        slug = re.search(r"letterboxd\.com/(?:[^/]+/)?film/([a-zA-Z0-9-]+)/?", url)
        if slug:
            return await self.get_tmdb_id(slug.group(1))
        parsed = urlparse(url)
        if (
            parsed.scheme != "https"
            or parsed.netloc not in {"boxd.it", "www.boxd.it"}
            or not _SAFE_SHORT_PATH_RE.fullmatch(parsed.path or "")
        ):
            return None
        return await self._resolve_cached_url(url, url)

    async def set_resolved_tmdb_id(self, film_slug: str, tmdb_id: Optional[int]) -> None:
        """Public hook for callers that resolved a slug via a different path
        (e.g. the RSS router's fuzzy TMDB-search fallback). Stores positive
        or negative result in the same Redis cache so the next sync skips
        the work."""
        if not film_slug:
            return
        r = await self._get_redis()
        await set_cached_tmdb_id(film_slug, tmdb_id, r)

    # ------------------------------------------------------------------
    # Popular this week
    # ------------------------------------------------------------------
    async def _fetch_popular_html(self) -> Optional[str]:
        """One attempt at the CSI fragment. None on any non-200 / error."""
        try:
            from curl_cffi import requests as curl_requests
        except ImportError:
            logger.warning("[scraper] curl_cffi missing — cannot hit Letterboxd /csi/")
            return None

        try:
            async with curl_requests.AsyncSession() as session:
                # Warm-up: seeds com.xk72.webparts.csrf in the session jar.
                # The /csi/ endpoint rejects requests without it.
                if not await letterboxd_queue.turn():
                    return None
                warmup = await session.get(
                    "https://letterboxd.com/",
                    headers=self.headers,
                    impersonate="chrome120",
                    timeout=15,
                )
                letterboxd_queue.answered(warmup.status_code)
                if warmup.status_code != 200:
                    logger.warning(f"[scraper] popular warmup -> {warmup.status_code}")
                    return None

                csi_headers = dict(self.headers)
                csi_headers["Accept"] = "*/*"  # CSI returns HTML fragments, not full docs
                csi_headers["Referer"] = "https://letterboxd.com/films/popular/this/week/"
                csi_headers["Sec-Fetch-Dest"] = "empty"
                csi_headers["Sec-Fetch-Mode"] = "cors"
                csi_headers["Sec-Fetch-Site"] = "same-origin"

                if not await letterboxd_queue.turn():
                    return None
                resp = await session.get(
                    LETTERBOXD_POPULAR_URL,
                    headers=csi_headers,
                    impersonate="chrome120",
                    timeout=15,
                )
                letterboxd_queue.answered(resp.status_code)
                if resp.status_code != 200:
                    logger.warning(f"[scraper] popular /csi/ -> {resp.status_code}")
                    return None
                return resp.text
        except Exception as e:
            logger.warning(f"[scraper] popular fetch failed: {e}")
            return None

    async def scrape_popular_this_week(self) -> List[Dict]:
        """Fetch Letterboxd's Popular This Week CSI fragment (warm-up CSRF + 2 retries)."""
        if not LETTERBOXD_POPULAR_AVAILABLE:
            return []
        # 403 cooldowns are transient/route-scoped; Redis 7d TTL preserves the last good snapshot.
        html: Optional[str] = None
        for attempt in range(3):
            if attempt:
                await asyncio.sleep(120)
            html = await self._fetch_popular_html()
            if html:
                break

        if not html:
            return []

        soup = BeautifulSoup(html, "html.parser")
        items = soup.select("li.posteritem")
        popular_movies: List[Dict] = []
        for item in items:
            try:
                rating_str = item.get("data-average-rating")
                rating = float(rating_str) if rating_str else 0.0

                div = item.select_one("div.react-component")
                if not div:
                    continue

                slug = div.get("data-item-slug")
                name_year = div.get("data-item-name")  # "Wicked (2024)"
                if not slug or not name_year:
                    continue

                m = re.match(r"(.*)\s\((\d{4})\)$", name_year)
                if m:
                    title = m.group(1)
                    year = int(m.group(2))
                else:
                    title = name_year
                    year = None

                popular_movies.append({
                    "title": title,
                    "year": year,
                    "letterboxd_slug": slug,
                    "letterboxd_rating": rating,
                })
            except Exception as e:
                logger.warning(f"Error parsing popular movie item: {e}")
                continue

        logger.info(f"Found {len(popular_movies)} popular films")
        return popular_movies

    async def scrape_popular_this_week_resolved(self) -> List[Dict]:
        """Same as `scrape_popular_this_week` but yields resolved items
        `{tmdb_id, letterboxd_rating}`. The Letterboxd rating (already in
        the CSI payload as `data-average-rating`) is preserved so consumers
        can use it as a curation / ordering signal — currently a quality
        filter in the engine's popular section.

        Slugs go through the cache and the catalogue, so a repeat run asks for almost none.
        """
        items = await self.scrape_popular_this_week()
        resolved: List[Dict] = []
        for it in items:
            slug = it.get("letterboxd_slug")
            if not slug:
                continue
            tid = await self.get_tmdb_id(slug, it.get("title"), it.get("year"))
            if tid is not None:
                resolved.append({
                    "tmdb_id": tid,
                    "letterboxd_rating": it.get("letterboxd_rating"),
                })
        return resolved

