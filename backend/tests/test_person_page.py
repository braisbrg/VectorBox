"""A person's page tells one person from another of the same name, and a film's page what it won."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from routers.directors import _roles
from services.phrase_words import awards_of
from services.tmdb_client import TMDBClient, spanish_texts

ACTOR, DIRECTOR = 13565, 51792
PEOPLE = {
    ACTOR: {"biography": "The King of Cool", "movie_credits": {"cast": [{"id": 1}, {"id": 2}], "crew": []}},
    DIRECTOR: {"biography": "Hunger, Shame", "deathday": None, "movie_credits": {"cast": [], "crew": [{"id": 10}, {"id": 11}]}},
}


def _tmdb(monkeypatch):
    client = TMDBClient.__new__(TMDBClient)

    async def request(path, params=None):
        if path == "/search/person":
            return {"results": [{"id": i, "name": "Steve McQueen", "profile_path": f"/{i}.jpg"} for i in PEOPLE] + [{"id": 9, "name": "Steve McQueen Jr."}]}
        return PEOPLE[int(path.rsplit("/", 1)[1])]

    stored = {}

    async def cached(key, ttl, fetch, **_):
        if key not in stored:
            stored[key] = json.loads(json.dumps(await fetch()))
        return stored[key]

    monkeypatch.setattr(client, "_make_request", request, raising=False)
    monkeypatch.setattr(client, "_cached_fetch", cached, raising=False)
    return client


@pytest.mark.asyncio
async def test_a_namesake_is_told_apart_by_the_films(monkeypatch):
    """2026-12-25: the page of the director of "Hunger" showed the photo and the life of the actor of "Bullitt", the first of that name in TMDB."""
    tmdb = _tmdb(monkeypatch)
    director = await tmdb.get_person("Steve McQueen", role="director", films=[10, 11, 12])
    actor = await tmdb.get_person("Steve McQueen", role="actor", films=[1])
    assert (director["tmdb_id"], actor["tmdb_id"]) == (DIRECTOR, ACTOR)
    assert director["credits"] == [10, 11]
    assert (await tmdb.get_person("Steve McQueen", role="writer"))["tmdb_id"] == ACTOR  # nothing to tell by: the best known


@pytest.mark.asyncio
async def test_the_trades_of_a_namesake_are_not_offered():
    def film(tid, **trades):
        return SimpleNamespace(**{"tmdb_id": tid, "director": None, "actor": None, "writer": None, "composer": None, "cinematographer": None, **trades})

    rows = [film(10, director=True, writer=True), film(11, director=True), film(1, actor=True), film(2, actor=True)]
    db = MagicMock(execute=AsyncMock(return_value=MagicMock(all=lambda: rows)))
    assert await _roles("Steve McQueen", [10, 11], db) == {"director": 2, "writer": 1}
    assert await _roles("Steve McQueen", None, db) == {"director": 2, "actor": 2, "writer": 1}  # TMDB did not answer


def test_an_award_is_said_once():
    parasite = awards_of(496243)
    assert {"palme d'or", "golden globe", "bafta", "oscar best film", "oscar best international film"} <= set(parasite)
    assert "cannes" not in parasite  # the Palme d'Or says it
    assert not [a for a in parasite if a.startswith("any")]
    godfather = awards_of(238)
    assert "golden globe best film" in godfather and "golden globe" not in godfather
    assert awards_of(-1) == []


def test_the_tagline_is_the_one_of_spain():
    """2026-12-25: a page in Spanish showed the tagline in English, though TMDB sends the Spanish one with the title."""
    def es(country, **data):
        return {"iso_639_1": "es", "iso_3166_1": country, "data": data}

    data = {"original_title": "Alien", "original_language": "en", "translations": {"translations": [
        es("MX", title="Alien", tagline="En el espacio nadie puede oírte gritar."), es("ES", title="Alien, el octavo pasajero", tagline="En el espacio, nadie puede oír tus gritos"),
    ]}}
    assert spanish_texts(data)[2] == "En el espacio, nadie puede oír tus gritos"
    assert spanish_texts({"translations": {"translations": [es("ES", title="Tesis", tagline="")]}})[2] is None
