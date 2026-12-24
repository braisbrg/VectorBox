"""A Letterboxd sync brings every film watched, its like and its review.

Found 2026-12-24. An account that had not synced since September got 10 films back:
Letterboxd's RSS stops at the ten latest films (two public feeds, 10 each), and the
diary page listed 66 viewings that never arrived. Another 52 films were marked as
watched without a diary entry, so only the member's list of films names them, and the
feed could recommend them as unseen. The feed's like is `memberLike`, the
code read `liked`, so each sync also wrote "not liked" over the like it had; and the
review was stored from a key nobody filled.
"""
import sys
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from routers import rss
from services import rss_service
from services.rss_service import RSSService
from services.scraper_service import ScraperService

FEED = """<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0" xmlns:letterboxd="https://letterboxd.com"><channel><title>x</title>
<item><guid isPermaLink="false">letterboxd-review-1</guid><letterboxd:filmTitle>Reviewed</letterboxd:filmTitle>
<letterboxd:memberLike>Yes</letterboxd:memberLike>
<description><![CDATA[ <p><img src="https://a.ltrbxd.com/x.jpg"/></p> <p>first &quot;line&quot;<br />second</p> <p><i>third</i></p> ]]></description></item>
<item><guid isPermaLink="false">letterboxd-watch-2</guid><letterboxd:filmTitle>Logged</letterboxd:filmTitle>
<letterboxd:memberLike>No</letterboxd:memberLike>
<description><![CDATA[ <p><img src="https://a.ltrbxd.com/x.jpg"/></p> <p>Watched on Tuesday December 15, 2026.</p> ]]></description></item>
<item><letterboxd:filmTitle>Bare</letterboxd:filmTitle></item>
</channel></rss>"""


@pytest.mark.asyncio
async def test_the_feed_gives_the_like_and_the_review(monkeypatch):
    real_client = httpx.AsyncClient
    monkeypatch.setattr(rss_service.httpx, "AsyncClient", lambda **_kw: real_client(
        transport=httpx.MockTransport(lambda _req: httpx.Response(200, text=FEED))))

    items = await RSSService(db=None).fetch_user_rss("someone")

    assert [(i["is_liked"], i["review"]) for i in items] == [
        (True, 'first "line"\nsecond\n\nthird'),
        (False, None),
        (None, None),  # nothing said about the like: unknown, so it erases nothing
    ]


def _row(slug, day, stars=None, again=False, liked=False):
    """A diary row, cut down from the real page of 2026-12-24."""
    return f"""<tr class="diary-entry-row viewing-poster-container">
<td class="col-daydate"><a class="daydate" href="/someone/diary/films/for/{day}/">1</a></td>
<td class="col-production"><div class="react-component figure" data-component-class="LazyPoster"
  data-item-name="{slug.title()} (2012)" data-item-slug="{slug}"></div></td>
<td class="col-rating">{f'<span class="rating rated-{stars}"></span>' if stars else ''}</td>
<td class="col-like"><span class="has-icon icon-16 icon-like"></span>
  {'<span class="has-icon icon-16 icon-liked hide-for-owner"></span>' if liked else ''}</td>
<td class="col-rewatch js-td-rewatch {'' if again else 'icon-status-off'}"></td></tr>"""


def _page(*rows, more):
    return f"<table>{''.join(rows)}</table>" + ('<a class="next" href="#">Older</a>' if more else "")


def _films(total, *tiles):
    """The list of films marked as watched, cut down from the real page of 2026-12-24."""
    return f"""<div id="content-nav"><h1 class="section-heading"><span title="{total}&nbsp;films">Watched</span></h1></div>
<ul>{''.join(f'<li class="griditem"><div class="react-component" data-item-name="{name}" data-item-slug="{slug}"></div><p class="poster-viewingdata">{marks}</p></li>' for slug, name, marks in tiles)}</ul>"""


STARS_AND_HEART = '<span class="rating -micro rated-7">x</span> <span class="like liked-micro has-icon icon-liked icon-16"></span>'
TILES = [
    ("latest", "Latest (2012)", ""),  # held under the same title, released a year apart
    ("renamed", "Another Title (1999)", ""),  # held under another title: its page tells
    ("dumbo", "Dumbo (1941)", STARS_AND_HEART),
    ("series", "Series (2020)", ""),
]


async def _sync(pages, known_total=None):
    """The real background sync; only network, Redis and database are fakes."""
    asked = []

    async def fetch(_self, url, referer=None, **_kw):
        asked.append(url)
        return pages.get(url)

    ids = {"latest": 1, "again": 2, "unrated": 3, "series": None, "old": 5, "renamed": 6, "dumbo": 7}
    diary = [(1, datetime(2026, 12, 21)), (2, None), (5, datetime(2026, 8, 11)), (6, None)]
    watched = [(1, "Latest", None, 2013, None), (6, "Renamed", "Renombrada", 1999, None)]
    db = MagicMock(commit=AsyncMock(), rollback=AsyncMock(), scalar=AsyncMock(return_value=2), execute=AsyncMock(
        side_effect=lambda stmt: MagicMock(all=lambda: watched if "original_title" in stmt.selected_columns else diary)))
    session = MagicMock(__aenter__=AsyncMock(return_value=db), __aexit__=AsyncMock(return_value=False))
    service = MagicMock(sync_items=AsyncMock(), sync_user_rss=AsyncMock(), aclose=AsyncMock())
    redis = AsyncMock(get=AsyncMock(return_value=known_total))
    service.resolver = AsyncMock(side_effect=lambda v, *_: ids[v["film_slug"]])
    with patch("config.AsyncSessionLocal", lambda: session), \
         patch.object(ScraperService, "_fetch_with_curl_cffi", fetch), \
         patch.object(rss, "_resolve_watchlist_tmdb_id", service.resolver), \
         patch.object(rss, "MovieService", return_value=MagicMock(close=AsyncMock())), \
         patch.object(rss, "RSSService", return_value=service), \
         patch.object(rss, "_invalidate_feed_cache", AsyncMock()), \
         patch.object(rss, "regroup_if_grown", AsyncMock()), \
         patch("services.cache_service.get_shared_redis", return_value=redis):
        await rss._run_sync_background(7, "someone", MagicMock())
    return service, asked, redis


@pytest.mark.asyncio
async def test_a_film_marked_as_watched_without_logging_it_arrives(caplog):
    films = {"https://letterboxd.com/someone/films/": _films(4, *TILES)}

    service, _, redis = await _sync(films)
    assert "skipped" not in caplog.text, caplog.text
    (added, user_id), _ = service.sync_items.await_args
    assert [(f["tmdb_id"], f["rating"], f["is_liked"], f.get("watched_date")) for f in added] == [(7, 3.5, True, None)]
    assert user_id == 7
    redis.set.assert_any_await("rss:films_count:7", 4)
    # A film held under the same title costs no request to Letterboxd.
    assert [c.args[0]["film_slug"] for c in service.resolver.await_args_list] == ["renamed", "dumbo", "series"]

    # The same total as last time: nothing was marked, so the list is not walked.
    service, asked, _ = await _sync(films, known_total="4")
    assert [c.args[0] for c in service.sync_items.await_args_list] == [[]], "only the (empty) diary was stored"
    assert sum("/films/" in u for u in asked) == 1


@pytest.mark.asyncio
async def test_a_list_cut_short_is_walked_again_next_time():
    """Letterboxd says 9 and 4 came: remembering 9 would hide the other five for good."""
    _, _, redis = await _sync({"https://letterboxd.com/someone/films/": _films(9, *TILES)})
    assert not [c for c in redis.set.await_args_list if c.args[0].startswith("rss:films_count")]


@pytest.mark.asyncio
async def test_a_sync_after_months_brings_what_the_feed_no_longer_carries(caplog):
    """A diary of three pages, the third already held."""
    pages = {
        "https://letterboxd.com/someone/diary/": _page(
            _row("latest", "2026/12/21", 8), _row("again", "2026/11/10", 9, again=True, liked=True), more=True),
        "https://letterboxd.com/someone/diary/films/page/2/": _page(
            _row("unrated", "2026/10/02"), _row("series", "2026/10/01"), more=True),
        "https://letterboxd.com/someone/diary/films/page/3/": _page(_row("old", "2026/08/11", 7), more=True),
    }
    service, asked, _ = await _sync(pages)

    assert "[diary]" not in caplog.text, caplog.text
    (viewings, user_id), _ = service.sync_items.await_args_list[0]
    # Oldest first, so each rewatch counts; what we hold at that date and what TMDB lacks stay out.
    assert [(v["tmdb_id"], v["watched_date"], v["rating"], v["rewatch"], v["is_liked"]) for v in viewings] == [
        (3, datetime(2026, 10, 2), None, False, False),
        (2, datetime(2026, 11, 10), 4.5, True, True),
    ]
    assert user_id == 7
    service.sync_user_rss.assert_awaited_once()
    # Page 3 held nothing new, so page 4 is never asked for.
    assert [u for u in asked if "/diary/" in u] == list(pages)
