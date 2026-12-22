"""VBS scoring snapshot — pins the v3-B formula (Letterboxd 40% + IMDb 25% + Meta 20% + TMDB 15%,
Bayesian shrinkage + 3-segment piecewise stretch + multi-platform coverage factor) against
representative films."""
import pytest
from dataclasses import dataclass
from typing import Optional

from services.omdb_client import OMDbClient
from models.external_schemas import OMDbResponse


def _client() -> OMDbClient:
    return OMDbClient.__new__(OMDbClient)  # skip __init__ to avoid API key check


def _omdb(imdb_rating: Optional[float] = None, imdb_votes: Optional[int] = None, metascore: Optional[int] = None) -> OMDbResponse:
    return OMDbResponse(
        Response="True",
        imdbRating=str(imdb_rating) if imdb_rating is not None else None,
        imdbVotes=f"{imdb_votes:,}" if imdb_votes is not None else None,
        Metascore=str(metascore) if metascore is not None else None,
    )


@dataclass
class _Case:
    label: str
    imdb_rating: Optional[float]
    imdb_votes: Optional[int]
    metascore: Optional[int]
    tmdb_average: Optional[float]
    tmdb_votes: Optional[int]
    expected: float  # ±0.5
    lb_rating: Optional[float] = None
    lb_votes: Optional[int] = None


# Representative films across the quality, platform, and coverage spectrum (VBS v3-B).
CASES = [
    _Case("Godfather (no LB, 3-source elite)",      9.2, 2_222_804, 100, 8.690,  22_852,  99.0),
    _Case("Pan's Labyrinth (no LB, 3-source high)", 8.2,   720_000,  98, 7.989,   8_500,  96.1),
    _Case("Inception (no LB, 3-source pop)",        8.8, 2_500_000,  74, 8.367,  37_270,  91.7),
    _Case("Whiplash (no LB, 3-source mid-high)",    8.5, 1_000_000,  88, 8.4,    16_000,  96.9),
    _Case("Catalog median film",                    6.7,    10_000,  60, 6.77,    1_000,  60.5),
    _Case("Sub-floor obscure film",                 3.8,       450,  25, 4.2,        80,  34.6),
    _Case("Single-source TMDB-only indie",          None,      None, None, 8.497,   590,  80.4),
    _Case("Two-source partial coverage",            8.0,    50_000, None, 7.8,    5_000,  91.5),
    _Case("No-TMDB, IMDb+Metacritic (1 crowd)",     8.0,    50_000,   88, None,    None,  78.4),
    _Case("Tad the Lost Explorer (4-src low LB)",   6.0,     2_607, None, 7.5,      357,  51.7, lb_rating=2.7, lb_votes=7_051),
    _Case("Twin Peaks FWWM (4-src cult rescue)",    7.3,   120_000,   46, 7.448,  2_000,  79.0, lb_rating=4.4, lb_votes=536_940),
    _Case("The Thing (4-src cult rescue)",          8.2,   500_000,   57, 8.073,  7_000,  88.2, lb_rating=4.3, lb_votes=1_562_487),
    _Case("Hereditary (4-src horror fairness)",     7.3,   400_000,   87, 7.298,  7_500,  85.2, lb_rating=3.9, lb_votes=3_018_448),
    _Case("Parasite (4-src elite ceiling)",         8.5, 1_000_000,   97, 8.489, 18_000,  99.0, lb_rating=4.5, lb_votes=6_096_639),
]


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.label)
def test_vbs_snapshot(case: _Case):
    omdb = _omdb(case.imdb_rating, case.imdb_votes, case.metascore)
    result = _client().calculate_vectorbox_score(
        omdb,
        case.tmdb_average,
        tmdb_vote_count=case.tmdb_votes,
        imdb_vote_count=case.imdb_votes,
        letterboxd_rating=case.lb_rating,
        letterboxd_vote_count=case.lb_votes,
    )
    assert result.score is not None, f"{case.label} returned None — formula likely broken"
    drift = abs(result.score - case.expected)
    assert drift <= 0.5, (
        f"{case.label}: expected ~{case.expected}, got {result.score:.2f} "
        f"(drift {drift:.2f} > 0.5). If intentional, regenerate the snapshot."
    )
