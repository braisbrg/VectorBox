"""
Letterboxd URI normalization and TMDB URI extraction helpers.
"""
import re
from typing import Optional


class CSVParser:
    """Parse and normalize Letterboxd film URIs."""

    # Matches /film/slug/, /username/film/slug/ and a rewatch's /username/film/slug/1/
    _FILM_SLUG_RE = re.compile(
        r"letterboxd\.com/(?:[^/]+/)?film/([a-zA-Z0-9_-]+)(?:/\d+)?/?$"
    )
    _TMDB_URI_RE = re.compile(r"letterboxd\.com/tmdb/(\d+)/?$")

    @staticmethod
    def normalize_letterboxd_uri(uri: str) -> Optional[str]:
        """
        Normalize a Letterboxd URI to canonical film URL format.
        Returns None if the URI cannot be normalized to a canonical film URL.
        """
        if not uri:
            return None
        uri = uri.strip()
        if "boxd.it/" in uri or "/tmdb/" in uri:
            return None
        match = CSVParser._FILM_SLUG_RE.search(uri)
        if match:
            return f"https://letterboxd.com/film/{match.group(1)}/"
        return None

    @staticmethod
    def tmdb_id_from_letterboxd_uri(uri: Optional[str]) -> Optional[int]:
        """Extract TMDB ID from a `letterboxd.com/tmdb/N` URI, or None."""
        match = CSVParser._TMDB_URI_RE.search((uri or "").strip())
        return int(match.group(1)) if match else None
