"""Regression tests for refresh_metadata.refresh_movie persistence.

The 2026-05-15 bug: refresh_movie called OMDb successfully, updated
`last_metadata_refresh`, but silently skipped writing `imdb_rating` and
`metacritic_rating`. ~552 catalog films had imdb_rating IS NULL despite
recent refresh timestamps.

These tests pin the contract going forward: every field the TMDB / OMDb
responses can carry MUST land in the corresponding Movie column. New
columns added to refresh_movie (or to the OMDb / TMDB response schemas)
should add an assertion here.

Pure-Python: mocks the two API clients with deterministic payloads —
no network, no real DB writes (mutates a plain Movie instance in memory).
"""
import pytest

pytest_plugins = ('pytest_asyncio',)

from datetime import date
from types import SimpleNamespace

from models.database import Movie
from models.external_schemas import OMDbResponse
from scripts.refresh_metadata import refresh_movie
from services.omdb_client import parse_oscar_wins


class _StubTMDB:
    """Returns a fixed payload from get_movie_details, ignores tmdb_id."""

    def __init__(self, payload):
        self._payload = payload

    async def get_movie_details(self, tmdb_id, force_refresh=False):
        return self._payload


class _StubOMDb:
    """Returns a fixed OMDbResponse and a vectorbox score from calculate_vectorbox_score."""

    def __init__(self, response, vb_score=72.5):
        self._response = response
        self._vb_score = vb_score

    async def fetch_movie_data(self, imdb_id):
        return self._response

    def score_row(self, movie):
        return SimpleNamespace(score=self._vb_score)


def _full_tmdb_payload():
    return {
        "vote_count": 2_345_678,
        "vote_average": 8.4,
        "popularity": 312.5,
        "poster_path": "/poster.jpg",
        "genres": [{"name": "Drama"}, {"name": "Crime"}],
        "runtime": 175,
        "overview": "Don Vito Corleone, head of a mafia family...",
        "original_language": "en",
        "keywords_flat": ["mafia", "family", "loyalty"],
        "directors": ["Francis Ford Coppola"],
        "cast": ["Marlon Brando", "Al Pacino", "James Caan"],
        "title_es": "El Padrino",
        "overview_es": "Don Vito Corleone, jefe de una familia mafiosa...",
        "imdb_id": "tt0068646",
        "tagline": "An offer you can't refuse.",
        "backdrop_path": "/backdrop.jpg",
        "adult": False,
        "belongs_to_collection": {"id": 230, "name": "The Godfather Collection"},
    }


def _full_omdb_response():
    return OMDbResponse(
        Response="True",
        imdbRating="9.2",
        imdbVotes="2,222,804",
        Metascore="100",
        Rated="R",
        Awards="Won 3 Oscars. 33 wins & 41 nominations total",
        Country="United States",
        Language="English, Italian, Latin",
    )


def _make_movie(**overrides):
    """Build a Movie instance with all the columns set to None / defaults so
    we can detect what refresh_movie writes."""
    m = Movie(
        id=1,
        tmdb_id=238,
        imdb_id="tt0068646",
        title="The Godfather",
        year=1972,
    )
    for k, v in overrides.items():
        setattr(m, k, v)
    return m


# ---------- happy path ----------


@pytest.mark.asyncio
async def test_refresh_persists_all_omdb_fields():
    """Regression for 2026-05-15 bug: imdb_rating + metacritic_rating + imdb_vote_count
    must all populate after a successful OMDb call."""
    movie = _make_movie()
    tmdb = _StubTMDB(_full_tmdb_payload())
    omdb = _StubOMDb(_full_omdb_response())

    ok = await refresh_movie(movie, tmdb, omdb)

    assert ok is True
    assert movie.imdb_rating == 9.2
    assert movie.metacritic_rating == 100
    assert movie.imdb_vote_count == 2_222_804
    assert movie.last_metadata_refresh is not None


@pytest.mark.asyncio
async def test_refresh_persists_all_omdb_extended_fields():
    """OMDb Rated / Awards / Country / Language (added 2026-05-15 migration o3p4q5r6s7t8)."""
    movie = _make_movie()
    tmdb = _StubTMDB(_full_tmdb_payload())
    omdb = _StubOMDb(_full_omdb_response())

    await refresh_movie(movie, tmdb, omdb)

    assert movie.mpaa_rating == "R"
    assert movie.awards_text == "Won 3 Oscars. 33 wins & 41 nominations total"
    assert movie.oscar_wins == 3
    assert movie.omdb_countries == ["United States"]
    assert movie.omdb_languages == ["English", "Italian", "Latin"]


@pytest.mark.asyncio
async def test_refresh_persists_all_tmdb_fields():
    """Every field TMDB.get_movie_details returns must land in the Movie row."""
    movie = _make_movie()
    tmdb = _StubTMDB(_full_tmdb_payload())
    omdb = _StubOMDb(_full_omdb_response())

    await refresh_movie(movie, tmdb, omdb)

    assert movie.vote_count == 2_345_678
    assert movie.vote_average == 8.4
    assert movie.popularity == 312.5
    assert movie.poster_path == "/poster.jpg"
    assert movie.genres == ["Drama", "Crime"]
    assert movie.runtime == 175
    assert movie.overview.startswith("Don Vito Corleone")
    assert movie.original_language == "en"
    assert movie.keywords == ["mafia", "family", "loyalty"]
    assert movie.directors == ["Francis Ford Coppola"]
    assert movie.cast == ["Marlon Brando", "Al Pacino", "James Caan"]
    assert movie.title_es == "El Padrino"
    assert movie.overview_es.startswith("Don Vito Corleone, jefe")
    assert movie.tagline == "An offer you can't refuse."
    assert movie.backdrop_path == "/backdrop.jpg"
    assert movie.is_adult is False
    assert movie.collection_id == 230
    assert movie.collection_name == "The Godfather Collection"
    assert movie.vectorbox_score == 72.5


# ---------- N/A handling (must not corrupt with the literal "N/A" string) ----------


@pytest.mark.asyncio
async def test_a_postponed_film_gets_its_new_date():
    """Found 2026-12-22: the refresh re-read the dates stored when the film was added, never TMDB's,
    so a postponed film kept its first date and left "upcoming" on a day it did not open."""
    movie = _make_movie(is_upcoming=True, release_dates={"ES": "2026-12-04"}, release_date_es=date(2026, 12, 4))
    payload = _full_tmdb_payload()
    payload["release_dates"] = {"results": [
        {"iso_3166_1": "ES", "release_dates": [{"type": 3, "release_date": "2099-03-01T00:00:00.000Z"}]},
    ]}

    assert await refresh_movie(movie, _StubTMDB(payload), _StubOMDb(_full_omdb_response())) is True
    assert movie.release_date_es == date(2099, 3, 1)
    assert movie.is_upcoming is True


@pytest.mark.asyncio
async def test_refresh_skips_na_omdb_fields():
    """OMDb returns "N/A" for missing data — never persist that as a real value.
    Existing values must also be preserved (don't downgrade a row that had data)."""
    movie = _make_movie(oscar_wins=4)  # row already had 4 Oscars
    tmdb = _StubTMDB(_full_tmdb_payload())
    omdb = _StubOMDb(
        OMDbResponse(
            Response="True",
            imdbRating="N/A",
            imdbVotes="N/A",
            Metascore="N/A",
            Rated="N/A",
            Awards="N/A",
            Country="N/A",
            Language="N/A",
        )
    )

    await refresh_movie(movie, tmdb, omdb)

    assert movie.imdb_rating is None
    assert movie.metacritic_rating is None
    assert movie.imdb_vote_count is None
    assert movie.mpaa_rating is None
    assert movie.awards_text is None
    assert movie.oscar_wins == 4  # preserved — not overwritten with 0
    assert movie.omdb_countries is None
    assert movie.omdb_languages is None


@pytest.mark.asyncio
async def test_refresh_preserves_existing_values_when_payload_lacks_keys():
    """If TMDB doesn't return a field, the existing Movie value must be kept,
    not overwritten with None. Guards against partial responses wiping data."""
    movie = _make_movie(
        vote_count=10_000,
        vote_average=7.5,
        popularity=99.0,
        poster_path="/old.jpg",
        runtime=120,
        overview="Old overview",
        original_language="ja",
    )
    sparse_payload = {}  # TMDB returned almost nothing
    tmdb = _StubTMDB(sparse_payload)
    omdb = _StubOMDb(OMDbResponse(Response="False", Error="movie not found"))

    await refresh_movie(movie, tmdb, omdb)

    assert movie.vote_count == 10_000
    assert movie.vote_average == 7.5
    assert movie.popularity == 99.0
    assert movie.poster_path == "/old.jpg"
    assert movie.runtime == 120
    assert movie.overview == "Old overview"
    assert movie.original_language == "ja"


# ---------- helper ----------


def test_parse_oscar_wins_recognises_won_n_oscars():
    assert parse_oscar_wins("Won 11 Oscars. 33 wins & 41 nominations total") == 11
    assert parse_oscar_wins("Won 3 Oscars") == 3


def test_parse_oscar_wins_returns_zero_for_nominations_only():
    assert parse_oscar_wins("Nominated for 3 BAFTA Film Awards. 5 wins & 12 nominations total") == 0
    assert parse_oscar_wins("1 win & 5 nominations total") == 0


def test_parse_oscar_wins_empty_and_na():
    assert parse_oscar_wins("") == 0
    assert parse_oscar_wins(None) == 0


# ---------- imdb_id backfill ----------


@pytest.mark.asyncio
async def test_refresh_backfills_missing_imdb_id_from_tmdb():
    """When a movie was ingested without imdb_id, TMDB's get_movie_details
    can supply it. refresh_movie must adopt it (and then the subsequent
    OMDb call uses it)."""
    movie = _make_movie(imdb_id=None)
    payload = _full_tmdb_payload()
    payload["imdb_id"] = "tt9999999"
    tmdb = _StubTMDB(payload)
    omdb = _StubOMDb(_full_omdb_response())

    await refresh_movie(movie, tmdb, omdb)

    assert movie.imdb_id == "tt9999999"


# ---------- TST-5: idempotency ----------


@pytest.mark.asyncio
async def test_refresh_returns_false_without_touching_omdb_when_tmdb_fails():
    """A TMDB miss must short-circuit before the OMDb call.

    maintenance_orchestrator Phase 1 bills one OMDb unit per SUCCESS on the
    strength of this ordering. It used to bill every iteration, so the DNS
    outage on 2026-07-26 was on course to charge ~19k units to the daily
    budget without a single OMDb request. If OMDb ever moves ahead of the
    TMDB fetch, that accounting silently goes wrong again — hence this test.
    """
    class _ExplodingOMDb:
        async def fetch_movie_data(self, imdb_id):
            raise AssertionError("OMDb must not be called when TMDB returns nothing")

        def calculate_vectorbox_score(self, *a, **kw):
            raise AssertionError("OMDb must not be called when TMDB returns nothing")

    movie = _make_movie()
    ok = await refresh_movie(movie, _StubTMDB(None), _ExplodingOMDb())
    assert ok is False


@pytest.mark.asyncio
@pytest.mark.parametrize("sent, kept", [({"title_es": None}, None), ({}, "Tiempos Violentos")])
async def test_refresh_drops_a_spanish_title_spain_does_not_use(sent, kept):
    """2026-12-24: Spain says Pulp Fiction. The old title goes, unless TMDB sent no translation at all."""
    payload = {k: v for k, v in _full_tmdb_payload().items() if k != "title_es"} | sent
    movie = _make_movie()
    movie.title_es = "Tiempos Violentos"
    assert await refresh_movie(movie, _StubTMDB(payload), _StubOMDb(_full_omdb_response()))
    assert movie.title_es == kept


@pytest.mark.asyncio
async def test_refresh_is_idempotent():
    """Running refresh_movie twice on the same payload produces the same final
    Movie state — no incremental side effects (no double-counting of arrays,
    no awards_text concatenation, no spurious flag flips). The maintenance
    cron runs daily; idempotency is a hard requirement."""
    tmdb_payload = _full_tmdb_payload()
    omdb_response = _full_omdb_response()

    tracked_fields = [
        "imdb_rating", "metacritic_rating", "imdb_vote_count",
        "mpaa_rating", "awards_text", "oscar_wins",
        "omdb_countries", "omdb_languages",
        "vote_count", "vote_average", "popularity",
        "poster_path", "genres", "runtime", "overview",
        "original_language", "keywords", "directors", "cast",
        "title_es", "overview_es",
        "tagline", "backdrop_path", "is_adult",
        "collection_id", "collection_name", "vectorbox_score",
    ]

    movie = _make_movie()
    await refresh_movie(movie, _StubTMDB(tmdb_payload), _StubOMDb(omdb_response))
    snapshot_1 = {f: getattr(movie, f) for f in tracked_fields}

    await refresh_movie(movie, _StubTMDB(tmdb_payload), _StubOMDb(omdb_response))
    snapshot_2 = {f: getattr(movie, f) for f in tracked_fields}

    assert snapshot_1 == snapshot_2, (
        "refresh_movie is not idempotent. Differing fields: " +
        str({k: (snapshot_1[k], snapshot_2[k]) for k in snapshot_1 if snapshot_1[k] != snapshot_2[k]})
    )
