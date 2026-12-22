"""The RSS sync stores the film's address, never the one of somebody's diary entry."""
import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services import rss_service
from services.rss_service import RSSService

FEED = """<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0" xmlns:letterboxd="https://letterboxd.com"><channel><title>x</title>
{items}
</channel></rss>"""
ITEM = """<item><title>{title}</title><link>{link}</link>
<letterboxd:filmTitle>{title}</letterboxd:filmTitle><letterboxd:filmYear>2010</letterboxd:filmYear></item>"""


@pytest.mark.asyncio
async def test_rewatch_link_becomes_the_film_and_an_unknown_one_nothing(monkeypatch):
    """77 films of the shared catalogue pointed at one person's diary: rewatch links end in /1/ (2026-12-22)."""
    links = [
        "https://letterboxd.com/someone/film/inception/",
        "https://letterboxd.com/someone/film/inception/1/",
        "https://letterboxd.com/someone/list/favourites/",
    ]
    body = FEED.format(items="".join(ITEM.format(title=f"Film {i}", link=link) for i, link in enumerate(links)))
    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        rss_service.httpx,
        "AsyncClient",
        lambda **_kw: real_client(transport=httpx.MockTransport(lambda _req: httpx.Response(200, text=body))),
    )

    items = await RSSService(db=None).fetch_user_rss("someone")

    film = "https://letterboxd.com/film/inception/"
    assert [item["uri"] for item in items] == [film, film, None]
