"""Centralized factory for building Movie ORM rows and Qdrant points."""
import asyncio
import logging
import os
import re
from datetime import date, datetime
from typing import Any, Dict, List, Optional, Tuple

from qdrant_client.models import PointStruct

from models.database import Movie
from models.external_schemas import qdrant_payload
from services.cinematic_enricher import generate_cinematic_description_for_movie
from services.embedding_service import EmbeddingService
from services.omdb_client import OMDbClient, parse_oscar_wins, split_omdb_csv
from services.tmdb_client import TMDBClient, extract_extended_tmdb_metadata

logger = logging.getLogger(__name__)

_NON_FILM_TITLE_RE = re.compile(
    r"(?i)\b(?:UFC\s\d+|WWE\s|AEW\s(?:Double|Revolution|Dynamite|All\sOut|Full\sGear|Forbidden|Collision)"
    r"|ROH\s(?:Supercard|Final\sBattle|Death\sBefore\sDishonor)|ONE\s(?:Championship|Fight\sNight)"
    r"|Bellator\s\d+|Glory\s\d+|PRIDE\s(?:FC|\d+)|WrestleMania\s\d|SummerSlam\s\d|Royal\sRumble\s\d"
    r"|NXT\sTakeOver|IMPACT\sWrestling|TNA\s(?:Slammiversary|Bound\sfor\sGlory)|Looney\sTunes\sCollector)\b"
)


def parse_iso_date(val: Any) -> Optional[date]:
    """Parse the YYYY-MM-DD prefix of a date value, returning None if malformed."""
    try:
        return date.fromisoformat(str(val)[:10])
    except (TypeError, ValueError):
        return None


def upcoming_release(movie: Any, country: Optional[str], today: Optional[date] = None) -> Optional[Dict]:
    """The "upcoming" contributor: where and when an unreleased film comes out, or None if it is out.

    `region` is the country the date belongs to: the reader's own, else the US, else the first to open.
    `out_in` is a country where it has already opened: the US, else the first (which may be a festival's).
    """
    cc, today = (country or "ES").upper(), today or date.today()
    columns = {"ES": getattr(movie, "release_date_es", None), "US": getattr(movie, "release_date_us", None)}
    known = {**(getattr(movie, "release_dates", None) or {}), **{c: d for c, d in columns.items() if d}}
    dates = {c: d for c, v in sorted(known.items()) if (d := parse_iso_date(v))}
    local = dates.get(cc)
    # Already out abroad and with no date here: the reader may well have seen it, there is nothing to announce.
    if (local and local <= today) or (not local and not getattr(movie, "is_upcoming", False)):
        return None
    out = {c: d for c, d in dates.items() if d <= today}
    ahead = {c: d for c, d in dates.items() if d > today}
    region = next((c for c in (cc, "US") if c in ahead), None) or min(ahead, key=ahead.get, default=cc if out else None)
    day = ahead.get(region)
    return {
        "type": "upcoming", "region": region, "out_in": "US" if "US" in out else min(out, key=out.get, default=None),
        "release_date": day.isoformat() if day else None,
    }


def extract_release_dates_map(details: Optional[Dict]) -> Dict[str, str]:
    """Extract ISO-country -> best release date (theatrical > digital > first) from TMDB details."""
    release_dates_map: Dict[str, str] = {}
    for country in ((details or {}).get("release_dates") or {}).get("results") or ():
        best_date = None
        for entry in country.get("release_dates") or ():
            if entry["type"] == 3:
                best_date = entry["release_date"]
                break
            if (entry["type"] == 4 and not best_date) or not best_date:
                best_date = entry["release_date"]
        if best_date:
            release_dates_map[country["iso_3166_1"]] = best_date.split("T")[0]
    return release_dates_map


def is_likely_non_film(
    title: Optional[str],
    year: Optional[int],
    runtime: Optional[int],
    genres: Optional[List[str]],
    directors: Optional[List[str]],
    overview: Optional[str],
) -> bool:
    """Conservative heuristic flagging sports/wrestling events (exempts unreleased films)."""
    if title and _NON_FILM_TITLE_RE.search(title):
        return True
    if year is not None and year > datetime.utcnow().year:
        return False
    if directors:
        return False
    weak = (
        not overview or len(overview.strip()) < 50,
        runtime is None or runtime == 0 or runtime > 240,
        not genres or genres == ["Action"],
    )
    return sum(weak) >= 2


class MovieFactory:
    """Constructs `(Movie, PointStruct, es_providers)` from TMDB/OMDb/embedding services."""

    def __init__(self, tmdb_client: TMDBClient, omdb_client: OMDbClient, embedding_service: EmbeddingService, groq_client=None):
        self.tmdb = tmdb_client
        self.omdb = omdb_client
        self.embedding_service = embedding_service
        self.groq_client = groq_client

    async def build_movie(self, tmdb_id: int, letterboxd_uri: Optional[str] = None) -> Tuple[Optional[Movie], Optional[PointStruct], Optional[Dict]]:
        try:
            details = await self.tmdb.get_movie_details(tmdb_id)
            if not details:
                return None, None, None

            imdb_id = (details.get("imdb_id") or "").strip() or None
            omdb_data = await self.omdb.fetch_movie_data(imdb_id) if imdb_id else None
            raw_votes = (omdb_data.imdbVotes or "").replace(",", "").strip() if omdb_data else ""
            imdb_vote_count = int(raw_votes) if raw_votes.isdigit() else None

            vb_score_data = self.omdb.calculate_vectorbox_score(
                omdb_data, details.get("vote_average"),
                tmdb_vote_count=details.get("vote_count"), imdb_vote_count=imdb_vote_count,
            )
            release_dates_map = extract_release_dates_map(details)
            all_rds = [d for d in (parse_iso_date(v) for v in release_dates_map.values()) if d]
            rd_str = (details.get("release_date") or "")[:4]
            year = int(rd_str) if rd_str.isdigit() else None
            genres = [g["name"] for g in details.get("genres", [])]
            directors = details.get("directors", [])
            collection = details.get("belongs_to_collection") or {}
            ext = extract_extended_tmdb_metadata(details)
            excluded = is_likely_non_film(details.get("title"), year, details.get("runtime"), genres, directors, details.get("overview"))

            mpaa = omdb_data.Rated if (omdb_data and omdb_data.Rated and omdb_data.Rated != "N/A") else None
            awards = omdb_data.Awards if (omdb_data and omdb_data.Awards and omdb_data.Awards != "N/A") else None
            movie = Movie(
                tmdb_id=tmdb_id,
                title=details.get("title"),
                original_title=details.get("original_title"),
                year=year,
                runtime=details.get("runtime"),
                genres=genres,
                overview=details.get("overview"),
                poster_path=details.get("poster_path"),
                backdrop_path=details.get("backdrop_path"),
                tagline=details.get("tagline") or None,
                tagline_es=details.get("tagline_es"),
                is_adult=bool(details.get("adult", False)),
                is_excluded=excluded,
                vote_average=details.get("vote_average"),
                vote_count=details.get("vote_count"),
                popularity=details.get("popularity"),
                original_language=details.get("original_language"),
                letterboxd_uri=letterboxd_uri or f"https://letterboxd.com/tmdb/{tmdb_id}",
                imdb_id=imdb_id,
                imdb_vote_count=imdb_vote_count,
                imdb_rating=vb_score_data.breakdown.imdb,
                metacritic_rating=vb_score_data.breakdown.meta,
                vectorbox_score=vb_score_data.score,
                title_es=details.get("title_es"),
                overview_es=details.get("overview_es"),
                collection_id=collection.get("id"),
                collection_name=collection.get("name"),
                keywords=details.get("keywords_flat", []),
                directors=directors,
                cast=ext["cast"] or details.get("cast", []),
                production_companies=ext["production_companies"],
                writers=ext["writers"],
                composers=ext["composers"],
                cinematographers=ext["cinematographers"],
                budget=ext["budget"],
                revenue=ext["revenue"],
                videos=ext["videos"],
                release_dates=release_dates_map,
                release_date_es=parse_iso_date(release_dates_map.get("ES")),
                release_date_us=parse_iso_date(release_dates_map.get("US")),
                release_date_ww=min(all_rds) if all_rds else None,
                mpaa_rating=mpaa,
                awards_text=awards,
                oscar_wins=parse_oscar_wins(awards) if awards else 0,
                omdb_countries=split_omdb_csv(omdb_data.Country) if omdb_data else None,
                omdb_languages=split_omdb_csv(omdb_data.Language) if omdb_data else None,
            )

            keywords = movie.keywords or []
            text_override = None
            if self.groq_client or os.getenv("GEMINI_API_KEY"):
                try:
                    text_override, model_used = await generate_cinematic_description_for_movie(
                        movie, self.groq_client, prefer_gemini=True
                    )
                    if model_used is not None:
                        movie.has_enriched_embedding = True
                        movie.enriched_by_model = model_used
                        movie.cinematic_description = text_override
                except Exception as e:
                    logger.warning(f"Cinematic enrichment failed for {movie.title}: {e}")
                    text_override = None

            loop = asyncio.get_running_loop()
            vector = await loop.run_in_executor(
                None,
                lambda: self.embedding_service.generate_embedding(
                    {"title": movie.title, "overview": movie.overview, "genres": movie.genres, "keywords": keywords},
                    text_override=text_override,
                ),
            )
            point = PointStruct(id=tmdb_id, vector=vector.tolist(), payload=qdrant_payload(movie))
            return movie, point, details.get("providers_data", {}).get("ES", {})
        except Exception as e:
            logger.error(f"Error building movie {tmdb_id}: {e}")
            return None, None, None

    def _process_release_dates(self, details: Dict) -> Dict[str, str]:
        return extract_release_dates_map(details)
