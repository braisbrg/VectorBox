"""TMDB client: what a film costs in Redis, and when the circuit breaker opens (2026-12-22)."""
import json
import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.tmdb_client import TMDBClient

RAW_BLOCKS = ("credits", "keywords", "translations", "videos", "watch/providers")
FILM = {
    "id": 27205,
    "title": "Inception",
    "overview": "A thief who steals corporate secrets through dream-sharing technology.",
    "keywords": {"keywords": [{"name": "dream"}]},
    "credits": {
        "cast": [{"name": "Leonardo DiCaprio", "order": 0}],
        "crew": [{"name": "Christopher Nolan", "job": "Director"}, {"name": "Hans Zimmer", "job": "Original Music Composer"}],
    },
    "translations": {"translations": [{"iso_639_1": "es", "data": {"title": "Origen", "overview": "Un ladrón que roba secretos a través de los sueños."}}]},
    "videos": {"results": [{"site": "YouTube", "type": "Trailer", "key": "EnTrail1", "official": True, "iso_639_1": "en"}]},
    "watch/providers": {"results": {"ES": {
        "link": "https://example.test",
        "flatrate": [{"provider_id": 8, "provider_name": "Netflix", "logo_path": "/n.jpg", "display_priority": 1}],
        "rent": [{"provider_id": 2, "provider_name": "Apple TV"}],
    }}},
}


class FakeRedis:
    def __init__(self):
        self.store = {}

    async def get(self, key):
        return self.store.get(key)

    async def setex(self, key, _ttl, value):
        self.store[key] = value

    async def delete(self, *keys):
        for key in keys:
            self.store.pop(key, None)


def _client(handler) -> TMDBClient:
    client = TMDBClient(client=httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="https://tmdb.test"))
    client.redis_client = FakeRedis()
    client.RATE_LIMIT_DELAY = 0
    return client


@pytest.mark.asyncio
async def test_cached_film_keeps_the_flat_fields_and_drops_the_raw_blocks():
    """7,042 cached films of 33 KB filled the 256 MB of Redis, so the feed cache was evicted (2026-12-22)."""
    client = _client(lambda _req: httpx.Response(200, json=FILM))

    film = await client.get_movie_details(27205)

    assert film["directors"] == ["Christopher Nolan"]
    assert film["cast"] == ["Leonardo DiCaprio"]
    assert film["composers"] == ["Hans Zimmer"]
    assert film["keywords_flat"] == ["dream"]
    assert film["title_es"] == "Origen"
    assert [v["key"] for v in film["videos_clean"]] == ["EnTrail1"]
    assert film["providers_data"] == {"ES": {"flatrate": [{"provider_id": 8, "provider_name": "Netflix"}]}}
    (cached,) = client.redis_client.store.values()
    assert json.loads(cached) == film
    assert not set(RAW_BLOCKS) & film.keys()


def _es(country, title):
    return {"iso_639_1": "es", "iso_3166_1": country, "data": {"title": title, "overview": f"Sinopsis de {country}."}}


@pytest.mark.asyncio
@pytest.mark.parametrize("language, original, title, rows, expected", [
    ("en", "Die Hard", "Die Hard", [_es("ES", "Jungla de cristal"), _es("MX", "Duro de matar")], "Jungla de cristal"),
    ("en", "Pulp Fiction", "Pulp Fiction", [_es("ES", ""), _es("MX", "Tiempos Violentos")], None),
    ("es", "El laberinto del fauno", "Pan's Labyrinth", [_es("ES", ""), _es("MX", "")], "El laberinto del fauno"),
    ("ja", "千と千尋の神隠し", "Spirited Away", [_es("ES", ""), _es("MX", "El viaje de Chihiro")], "El viaje de Chihiro"),
    ("en", "Only Abroad", "Only Abroad", [_es("MX", "Sólo afuera")], "Sólo afuera"),
])
async def test_the_spanish_title_is_the_one_used_in_spain(language, original, title, rows, expected):
    """TMDB lists Spain before Mexico and the last one won: "Duro de matar", "Sueño de fuga" (2026-12-24)."""
    film = {**FILM, "original_language": language, "original_title": original, "title": title, "translations": {"translations": rows}}
    client = _client(lambda _req: httpx.Response(200, json=film))

    details = await client.get_movie_details(1)

    assert details["title_es"] == expected
    assert details["overview_es"] == f"Sinopsis de {rows[0]['iso_3166_1']}."


@pytest.mark.asyncio
async def test_bulk_refresh_leaves_nothing_in_the_cache():
    """The maintenance pass refreshes ~16,400 films with force_refresh, and stored every one of them (2026-12-22)."""
    client = _client(lambda _req: httpx.Response(200, json=FILM))
    await client.get_movie_details(27205)
    assert client.redis_client.store

    film = await client.get_movie_details(27205, force_refresh=True)

    assert film["title"] == "Inception"
    assert client.redis_client.store == {}


@pytest.mark.asyncio
async def test_breaker_counts_consecutive_failures_only():
    """The failure count never went down while the breaker was closed: three errors in weeks opened it (2026-12-22)."""
    replies = iter([500, 200, 500, 200, 500, 200])
    client = _client(lambda _req: httpx.Response(next(replies), json={"ok": True}))

    answers = [await client._make_request("/x") for _ in range(6)]

    assert client.cb_state == "CLOSED"
    assert answers[1::2] == [{"ok": True}] * 3


@pytest.mark.asyncio
async def test_breaker_still_opens_after_three_failures_in_a_row():
    """Guards the other side of the fix above (2026-12-22)."""
    client = _client(lambda _req: httpx.Response(500))

    for _ in range(3):
        await client._make_request("/x")

    assert client.cb_state == "OPEN"
