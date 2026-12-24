"""Letterboxd is asked once for each thing, in one line, and not while it refuses us.

Measured 2026-12-24, with this same fake site, for a reader with 460 films and a watchlist
of 660: a first sync made 794 requests, one page per film nobody had asked for yet, though
our catalogue held them all; it is 33 now. A day with one film logged made 34, because
logging takes the film off the watchlist and that drop was read as a removal made by hand;
it is 4. Each sync paced itself or did not, so ten people joining at once were ten crawlers,
and a block was answered with three tries for every film left.
"""
import asyncio
import json
import math
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from routers import rss
from services import scraper_service
from services.rss_service import RSSService
from services.scraper_service import ScraperService

SITE = "https://letterboxd.com/someone/"


class Redis(dict):
    async def get(self, key):
        return dict.get(self, key)

    async def set(self, key, value, **_kw):
        self[key] = str(value)
        return True


class Reader:
    """A member's Letterboxd, and our rows of them. Film n is `film-n`, "Film n", TMDB id n."""

    def __init__(self, watched, watchlist, catalogue=()):
        self.films, self.watchlist, self.diary = list(watched), list(watchlist), []
        self.ours = {}  # tmdb id -> {"watched", "watchlist"}
        self.catalogue = set(catalogue)
        self.asked = []
        self.redis = Redis()

    # --- the site
    def _tile(self, n):
        return (f'<div data-component-class="LazyPoster" data-item-name="Film {n} (2000)" '
                f'data-item-slug="film-{n}"></div>')

    def page(self, url):
        path = url.removeprefix(SITE)
        number = int(path.split("page/")[1].strip("/")) if "page/" in path else 1
        if path.startswith("diary"):
            rows = self.diary[(number - 1) * 50:number * 50]
            return "".join(f'<tr class="diary-entry-row"><td><a class="daydate" href="/for/{day}/">1</a>'
                           f'{self._tile(n)}</td></tr>' for n, day in rows).join(("<table>", "</table>"))
        if path.startswith("films"):
            rows, size = self.films, 72
        elif path.startswith("watchlist"):
            rows, size = self.watchlist, 28
        else:
            return f'<body data-tmdb-id="{url.rstrip("/").rsplit("-", 1)[1]}"></body>'
        tiles = "".join(f'<li class="griditem">{self._tile(n)}</li>' for n in rows[(number - 1) * size:number * size])
        return (f'<div id="content-nav"><h1><span title="{len(rows)} films"></span></h1></div>'
                f'<section data-num-entries="{len(rows)}">{tiles}</section>'
                + ('<a class="next"></a>' if number < math.ceil(len(rows) / size) else ""))

    # --- our database
    async def scalar(self, _stmt):
        return sum(r["watched"] for r in self.ours.values())

    async def execute(self, stmt):
        params = stmt.compile().params
        if stmt.is_update:
            for n in next(v for v in params.values() if isinstance(v, (list, tuple, set))):
                self.ours[n]["watchlist"] = False
            return None
        sql, columns = str(stmt), [c.key for c in stmt.selected_columns]
        if "user_ratings" not in sql:  # our catalogue, by title
            n = int(params["title_1"].split()[1])
            return MagicMock(scalars=lambda: MagicMock(all=lambda: [n] if n in self.catalogue else []))
        if len(columns) > 5:  # the reader's row for one film
            row = self.ours.setdefault(params["movie_id_1"], {"watched": False, "watchlist": False})
            return MagicMock(scalars=lambda: MagicMock(first=lambda: _Row(row)))
        mark = "watched" if "is_watched IS true" in sql else "watchlist"
        held = [n for n, r in self.ours.items() if r[mark]]
        if columns[0] == "movie_id":  # what a whole walk did not see
            rows = [(n, f"Film {n}", None, 2000, None) for n in held if n not in params["movie_id_1"]]
        elif "original_title" in columns:
            rows = [(n, f"Film {n}", None, 2000, None) for n in held]
        elif "watched_date" in columns:
            rows = [(n, None) for n in held]
        else:
            rows = [(n, n)[:len(columns)] for n in held]
        return MagicMock(all=lambda: rows)

    async def store(self, items, _user_id):
        for item in items:
            self.ours.setdefault(item["tmdb_id"], {"watched": False, "watchlist": False})["watched"] = True


class _Row:
    watchlist_rank = 0

    def __init__(self, row):
        self.__dict__["row"] = row

    is_watchlist = property(lambda self: self.row["watchlist"], lambda self, value: self.row.update(watchlist=value))


@pytest.fixture
def sync(monkeypatch, caplog):
    """The real background sync; returns the addresses it asked for."""
    async def run(reader):
        reader.asked = []

        async def fetch(_self, url, **_kw):
            reader.asked.append(url)
            return reader.page(url)

        db = SimpleNamespace(execute=reader.execute, scalar=reader.scalar, add=MagicMock(),
                             commit=AsyncMock(), rollback=AsyncMock())
        monkeypatch.setattr("config.AsyncSessionLocal", lambda: MagicMock(
            __aenter__=AsyncMock(return_value=db), __aexit__=AsyncMock(return_value=False)))
        monkeypatch.setattr("services.cache_service.get_shared_redis", lambda *_: reader.redis)
        monkeypatch.setattr(ScraperService, "_fetch_with_curl_cffi", fetch)
        monkeypatch.setattr(rss, "RSSService", lambda *_a, **_k: SimpleNamespace(
            sync_items=reader.store, sync_user_rss=AsyncMock(), aclose=AsyncMock()))
        monkeypatch.setattr(rss, "MovieService", lambda *_a, **_k: SimpleNamespace(
            get_or_create_movie=AsyncMock(side_effect=lambda tmdb_id, **_: SimpleNamespace(id=tmdb_id)), close=AsyncMock()))
        monkeypatch.setattr(rss, "_invalidate_feed_cache", AsyncMock())
        monkeypatch.setattr(rss, "regroup_if_grown", AsyncMock())
        monkeypatch.setattr("services.onboarding_service.maybe_complete_onboarding", AsyncMock())
        await rss._run_sync_background(7, "someone", MagicMock())
        assert "failed" not in caplog.text and "skipped" not in caplog.text, caplog.text
        return reader.asked
    return run


@pytest.mark.asyncio
async def test_a_first_sync_asks_for_the_pages_and_not_for_the_films_we_hold(sync):
    reader = Reader(watched=range(1, 461), watchlist=range(1000, 1660), catalogue=range(2000))
    asked = await sync(reader)
    # 1 diary, 7 of films, 24 of watchlist and none past the end.
    assert len(asked) == len(set(asked)) == 32
    assert sum(r["watched"] for r in reader.ours.values()) == 460
    assert sum(r["watchlist"] for r in reader.ours.values()) == 660

    # Nothing changed: one page of each list.
    assert len(await sync(reader)) == 3


@pytest.mark.asyncio
async def test_a_film_we_do_not_hold_is_asked_for_once(sync):
    reader = Reader(watched=range(1, 4), watchlist=range(1000, 1010), catalogue=range(1009))
    assert [u for u in await sync(reader) if "/film/" in u] == ["https://letterboxd.com/film/film-1009/"]
    reader.redis.pop("rss:wl_lb_count:7")  # so the whole list is walked again
    assert not [u for u in await sync(reader) if "/film/" in u]


@pytest.mark.asyncio
async def test_logging_a_film_from_the_watchlist_does_not_walk_the_lists(sync):
    reader = Reader(watched=range(1, 461), watchlist=range(1000, 1660), catalogue=range(2000))
    await sync(reader)

    reader.watchlist.remove(1500)
    reader.films.append(1500)
    reader.diary.insert(0, (1500, "2026/12/23"))
    assert len(await sync(reader)) == 3
    assert reader.ours[1500] == {"watched": True, "watchlist": False}
    assert sum(r["watchlist"] for r in reader.ours.values()) == 659

    # And the next day the counts are the new ones.
    assert len(await sync(reader)) == 3


@pytest.mark.asyncio
async def test_what_the_diary_does_not_explain_still_walks_the_list(sync):
    reader = Reader(watched=range(1, 461), watchlist=range(1000, 1660), catalogue=range(2000))
    await sync(reader)

    # One taken off by hand, and one marked as watched without logging it.
    reader.watchlist.remove(1500)
    reader.films.append(1900)
    asked = await sync(reader)
    assert sum("/watchlist/" in u for u in asked) == 24 and sum("/films/" in u for u in asked) == 7
    assert not reader.ours[1500]["watchlist"] and reader.ours[1900]["watched"]


@pytest.mark.asyncio
async def test_a_reader_who_keeps_logged_films_on_the_watchlist_keeps_them_here(sync):
    """Letterboxd lets a member turn that off: the total did not drop, so nothing left the list."""
    reader = Reader(watched=range(1, 4), watchlist=range(1000, 1060), catalogue=range(2000))
    await sync(reader)
    reader.films.append(1050)
    reader.diary.insert(0, (1050, "2026/12/23"))
    await sync(reader)
    assert reader.ours[1050] == {"watched": True, "watchlist": True}


@pytest.mark.asyncio
async def test_a_name_with_a_namesake_is_asked(monkeypatch):
    """A year in the slug is Letterboxd's own mark: `split-2016` matched another Split of ours."""
    held = {"Split": [1], "Hunger": [1, 2], "Alone": [3]}
    db = SimpleNamespace(execute=AsyncMock(side_effect=lambda stmt: MagicMock(
        scalars=lambda: MagicMock(all=lambda: held[stmt.compile().params["title_1"]]))))
    monkeypatch.setattr("config.AsyncSessionLocal", lambda: MagicMock(
        __aenter__=AsyncMock(return_value=db), __aexit__=AsyncMock(return_value=False)))
    redis = Redis()
    monkeypatch.setattr("services.cache_service.get_shared_redis", lambda *_: redis)
    scraper = ScraperService()
    scraper._fetch_with_curl_cffi = AsyncMock(return_value='<body data-tmdb-id="99"></body>')
    asks = [("split-2016", "Split", 2016), ("hunger", "Hunger", 2023), ("alone", "Alone", None), ("alone", "Alone", 2020)]
    assert [await ScraperService.get_tmdb_id(scraper, *a) for a in asks[:3]] == [99, 99, 99]
    redis.clear()
    assert await scraper.get_tmdb_id(*asks[3]) == 3
    assert scraper._fetch_with_curl_cffi.await_count == 3


@pytest.fixture
def letterboxd(monkeypatch):
    """The real fetcher over a fake connection and a fake clock. `state["status"]` is what it answers."""
    state = {"now": 100.0, "status": 200, "asked": []}
    real_sleep = asyncio.sleep

    async def sleep(seconds):
        state["now"] += seconds
        await real_sleep(0)

    class Session:
        __aenter__ = AsyncMock(side_effect=lambda: Session())
        __aexit__ = AsyncMock(return_value=False)

        async def get(self, _url, **_kw):
            state["asked"].append(state["now"])
            return SimpleNamespace(status_code=state["status"], text="<html></html>")

    monkeypatch.setattr("curl_cffi.requests.AsyncSession", lambda: MagicMock(
        __aenter__=AsyncMock(return_value=Session()), __aexit__=AsyncMock(return_value=False)))
    monkeypatch.setattr(scraper_service.asyncio, "sleep", sleep)
    monkeypatch.setattr(scraper_service, "time", SimpleNamespace(monotonic=lambda: state["now"]))
    monkeypatch.setattr(scraper_service, "letterboxd_queue", scraper_service._LetterboxdQueue())
    return state


@pytest.mark.asyncio
async def test_ten_people_at_once_wait_in_one_line(letterboxd):
    await asyncio.gather(*(ScraperService()._fetch_with_curl_cffi(f"{SITE}{n}/") for n in range(10)))
    gaps = [b - a for a, b in zip(letterboxd["asked"], letterboxd["asked"][1:])]
    assert len(gaps) == 9 and min(gaps) >= 0.8 * scraper_service.LETTERBOXD_MIN_DELAY_S


@pytest.mark.asyncio
async def test_a_block_is_not_answered_with_more_requests(letterboxd):
    scraper = ScraperService()
    letterboxd["status"] = 403
    for n in range(200):
        assert await scraper._fetch_with_curl_cffi(f"{SITE}{n}/") is None
    assert len(letterboxd["asked"]) == 3 * scraper_service.MAX_REFUSALS

    letterboxd["status"] = 200
    letterboxd["now"] += scraper_service.REFUSED_PAUSE_S
    assert await scraper._fetch_with_curl_cffi(SITE) == "<html></html>"


@pytest.mark.asyncio
async def test_a_private_profile_does_not_close_the_line_for_the_rest(letterboxd):
    scraper = ScraperService()
    for _ in range(4):
        letterboxd["status"] = 403
        for page in ("diary", "films", "watchlist"):
            await scraper._fetch_with_curl_cffi(f"{SITE}{page}/")
        letterboxd["status"] = 200
        assert await scraper._fetch_with_curl_cffi(SITE)


@pytest.mark.asyncio
async def test_trying_filters_in_a_group_asks_once_for_each_guest(monkeypatch):
    redis = Redis()
    monkeypatch.setattr("services.cache_service.get_shared_redis", lambda *_: redis)
    service = RSSService(db=None, qdrant=SimpleNamespace(get_vectors_batch=AsyncMock(return_value={})))
    service.fetch_user_rss = AsyncMock(return_value=[{"tmdb_id": 5, "rating": 4.0, "watched_date": object()}])
    service._maybe_fetch_likes_centroid = AsyncMock(return_value=None)
    first, again = [await service._collect_guest_rss_only("Guest") for _ in range(2)]
    assert first == again and first["loved"] == [5]
    service.fetch_user_rss.assert_awaited_once()
    assert json.loads(redis["groupsync:rss:guest"]) == [{"tmdb_id": 5, "rating": 4.0}]
