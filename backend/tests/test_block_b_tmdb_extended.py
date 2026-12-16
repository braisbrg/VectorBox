"""Hermetic unit tests for Block B: free TMDB extended metadata extraction & persistence."""
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from models.database import Movie
from models.external_schemas import OMDbResponse, qdrant_payload
from routers.movies import _serialize_movie_detail
from scripts.refresh_metadata import refresh_movie
from services.movie_factory import MovieFactory
from services.qdrant_service import QdrantService
from services.tmdb_client import extract_extended_tmdb_metadata, pick_primary_trailer_key


def _rich_tmdb_payload() -> dict:
    return {
        "id": 27205,
        "title": "Inception",
        "original_title": "Inception",
        "release_date": "2010-07-16",
        "runtime": 148,
        "genres": [{"name": "Action"}, {"name": "Science Fiction"}],
        "overview": "A thief who steals corporate secrets through dream-sharing technology.",
        "poster_path": "/poster.jpg",
        "backdrop_path": "/backdrop.jpg",
        "tagline": "Your mind is the scene of the crime.",
        "adult": False,
        "vote_average": 8.4,
        "vote_count": 35000,
        "popularity": 120.5,
        "original_language": "en",
        "imdb_id": "tt1375666",
        "budget": 160_000_000,
        "revenue": 2_923_706_026,  # Exceeds 32-bit INT max (2.147B) to pin BIGINT handling
        "belongs_to_collection": {"id": 999, "name": "Test Collection"},
        "production_companies": [
            {"id": 1, "name": "Legendary Pictures"},
            {"id": 2, "name": "Syncopy"},
            {"id": 3, "name": "Warner Bros. Pictures"},
            {"id": 4, "name": "Syncopy"},  # duplicate
        ],
        "keywords": {"keywords": [{"name": "dream"}, {"name": "heist"}]},
        "keywords_flat": ["dream", "heist"],
        "directors": ["Christopher Nolan"],
        "credits": {
            "cast": [
                {"name": f"Actor {i}", "order": i} for i in range(9, -1, -1)
            ],
            "crew": [
                {"name": "Story Writer", "job": "Story"},
                {"name": "Christopher Nolan", "job": "Director"},
                {"name": "Christopher Nolan", "job": "Screenplay"},
                {"name": "Jonathan Nolan", "job": "Writer"},
                {"name": "Hans Zimmer", "job": "Original Music Composer"},
                {"name": "Fallback Musician", "job": "Music"},
                {"name": "Wally Pfister", "job": "Director of Photography"},
            ],
        },
        "videos": {
            "results": [
                {"site": "Vimeo", "type": "Trailer", "key": "vimeo123", "official": True, "iso_639_1": "en"},
                {"site": "YouTube", "type": "Clip", "key": "clip1234", "official": True, "iso_639_1": "en"},
                {"site": "YouTube", "type": "Trailer", "key": "bad key!", "official": True, "iso_639_1": "en"},
                {"site": "YouTube", "type": "Teaser", "key": "Teaser01", "official": True, "iso_639_1": "en", "name": "Teaser", "published_at": "2010-05-01T00:00:00Z"},
                {"site": "YouTube", "type": "Trailer", "key": "EsTrail1", "official": True, "iso_639_1": "es", "name": "Trailer ES", "published_at": "2010-06-01T00:00:00Z"},
                {"site": "YouTube", "type": "Trailer", "key": "EnTrail1", "official": True, "iso_639_1": "en", "name": "Official Trailer", "published_at": "2010-06-15T00:00:00Z"},
                {"site": "YouTube", "type": "Trailer", "key": "EnTrail1", "official": True, "iso_639_1": "en", "name": "Duplicate Key"},
                {"site": "YouTube", "type": "Trailer", "key": "FanCut01", "official": False, "iso_639_1": "en", "name": "Fan Cut"},
            ]
        },
        "translations": {"translations": []},
        "release_dates": {"results": []},
    }


def test_extract_extended_tmdb_metadata_shapes_and_prioritizes():
    ext = extract_extended_tmdb_metadata(_rich_tmdb_payload())

    assert ext["cast"] == [f"Actor {i}" for i in range(8)]
    assert ext["production_companies"] == ["Legendary Pictures", "Syncopy", "Warner Bros. Pictures"]
    # Screenplay + Writer precede Story
    assert ext["writers"] == ["Christopher Nolan", "Jonathan Nolan", "Story Writer"]
    # Prefers Original Music Composer over generic Music when present
    assert ext["composers"] == ["Hans Zimmer"]
    assert ext["cinematographers"] == ["Wally Pfister"]
    assert ext["budget"] == 160_000_000
    assert ext["revenue"] == 2_923_706_026

    # Top 3 valid YouTube Trailer/Teaser: official EN Trailer > official ES Trailer > official EN Teaser
    assert [v["key"] for v in ext["videos"]] == ["EnTrail1", "EsTrail1", "Teaser01"]
    assert pick_primary_trailer_key(ext["videos"]) == "EnTrail1"


def test_extract_extended_tmdb_zero_budget_and_music_fallback():
    ext = extract_extended_tmdb_metadata({
        "budget": 0,
        "revenue": -5,
        "credits": {"crew": [{"name": "Joe Hisaishi", "job": "Music"}]},
        "videos": {"results": []},
    })
    assert ext["budget"] is None
    assert ext["revenue"] is None
    assert ext["composers"] == ["Joe Hisaishi"]
    assert ext["videos"] == []
    assert pick_primary_trailer_key([]) is None


@pytest.mark.asyncio
async def test_movie_factory_build_movie_persists_extended_metadata():
    payload = _rich_tmdb_payload()
    tmdb = SimpleNamespace(get_movie_details=AsyncMock(return_value=payload))
    omdb = SimpleNamespace(
        fetch_movie_data=AsyncMock(return_value=OMDbResponse(Response="True", imdbRating="8.8", imdbVotes="2,500,000")),
        calculate_vectorbox_score=lambda *a, **kw: SimpleNamespace(
            score=91.5, breakdown=SimpleNamespace(imdb=8.8, meta=74)
        ),
    )
    emb = SimpleNamespace(generate_embedding=lambda *a, **kw: np.ones(768, dtype=np.float32))
    factory = MovieFactory(tmdb, omdb, emb, groq_client=None)

    movie, point, _ = await factory.build_movie(27205)

    assert movie is not None
    assert point is not None
    assert len(movie.cast) == 8
    assert movie.production_companies == ["Legendary Pictures", "Syncopy", "Warner Bros. Pictures"]
    assert movie.writers == ["Christopher Nolan", "Jonathan Nolan", "Story Writer"]
    assert movie.composers == ["Hans Zimmer"]
    assert movie.cinematographers == ["Wally Pfister"]
    assert movie.budget == 160_000_000
    assert movie.revenue == 2_923_706_026
    assert point.payload["production_companies"] == ["Legendary Pictures", "Syncopy", "Warner Bros. Pictures"]
    assert len(point.payload["cast"]) == 8


@pytest.mark.asyncio
async def test_refresh_movie_persists_extended_metadata_idempotently():
    payload = _rich_tmdb_payload()
    movie = Movie(tmdb_id=27205, title="Inception")
    tmdb = SimpleNamespace(get_movie_details=AsyncMock(return_value=payload))
    omdb = SimpleNamespace(
        fetch_movie_data=AsyncMock(return_value=None),
        score_row=lambda m: SimpleNamespace(score=88.0),
    )

    ok = await refresh_movie(movie, tmdb, omdb)
    assert ok is True
    assert movie.production_companies == ["Legendary Pictures", "Syncopy", "Warner Bros. Pictures"]
    assert movie.composers == ["Hans Zimmer"]
    assert movie.cinematographers == ["Wally Pfister"]
    assert movie.budget == 160_000_000
    assert movie.revenue == 2_923_706_026
    assert pick_primary_trailer_key(movie.videos) == "EnTrail1"

    # Partial payload without extended keys must preserve existing extended metadata
    await refresh_movie(movie, SimpleNamespace(get_movie_details=AsyncMock(return_value={"title": "Inception"})), omdb)
    assert movie.production_companies == ["Legendary Pictures", "Syncopy", "Warner Bros. Pictures"]


def test_serialize_movie_detail_and_qdrant_studio_filter():
    d = _serialize_movie_detail(
        27205,
        title="Inception",
        year=2010,
        runtime=148,
        genres=["Action"],
        overview="Dreams.",
        poster_url="/p.jpg",
        backdrop_path="/b.jpg",
        directors=["Christopher Nolan"],
        cast=[f"Actor {i}" for i in range(8)],
        tagline="Tagline",
        title_es="Origen",
        overview_es="Sueños.",
        vote_average=8.4,
        vote_count=35000,
        letterboxd_rating=4.2,
        letterboxd_vote_count=1200000,
        production_companies=["Syncopy", "Studio Ghibli"],
        writers=["Christopher Nolan"],
        composers=["Hans Zimmer"],
        cinematographers=["Wally Pfister"],
        budget=160_000_000,
        revenue=836_800_000,
        videos=[{"key": "EnTrail1", "name": "Official Trailer", "type": "Trailer", "official": True, "lang": "en"}],
    )
    assert d["letterboxd_rating"] == 4.2
    assert d["letterboxd_vote_count"] == 1200000
    assert d["production_companies"] == ["Syncopy", "Studio Ghibli"]
    assert d["trailer_key"] == "EnTrail1"
    assert d["composers"] == ["Hans Zimmer"]
    assert "production_companies" in QdrantService.FILTER_KEYS
    m = Movie(tmdb_id=1, title="Test", genres=[], keywords=[], directors=[], cast=[], production_companies=["A24"])
    assert qdrant_payload(m)["production_companies"] == ["A24"]
