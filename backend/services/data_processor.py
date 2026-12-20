import csv
from datetime import date, datetime
import io
import logging
import math
from typing import Dict, List, Optional, Tuple
import zipfile
from fastapi import UploadFile, HTTPException

from services.csv_parser import CSVParser

logger = logging.getLogger(__name__)


def _is_missing(value) -> bool:
    """Return True for None, float NaN, or blank/'nan' strings (matches pandas null semantics for CSV cells)."""
    if value is None:
        return True
    if isinstance(value, float):
        return math.isnan(value)
    if isinstance(value, str):
        s = value.strip()
        return not s or s.lower() == "nan"
    return False


def _read_csv_rows(buf: io.BytesIO, *, row_budget: Optional[int] = None) -> List[Dict[str, str]]:
    """Decode a UTF-8 (optional BOM) CSV buffer into a list of row dicts via stdlib csv."""
    text_stream = io.TextIOWrapper(buf, encoding="utf-8-sig", newline="")
    reader = csv.DictReader(text_stream)
    if row_budget is None:
        return list(reader)
    rows: List[Dict[str, str]] = []
    for row in reader:
        if len(rows) >= row_budget:
            raise HTTPException(
                status_code=400,
                detail=f"Export exceeds maximum supported film count ({DataProcessor.MAX_CSV_ROWS} rows)",
            )
        rows.append(row)
    return rows


class DataProcessor:
    REQUIRED_FILES = ['ratings.csv', 'watchlist.csv', 'watched.csv']
    OPTIONAL_FILES = ['likes/films.csv', 'diary.csv'] # Sometimes just 'likes.csv' depending on export version
    MAX_ENTRY_SIZE = 50 * 1024 * 1024
    MAX_TOTAL_UNCOMPRESSED = 100 * 1024 * 1024
    MAX_CSV_ROWS = 20_000

    @staticmethod
    def _read_zip_entry(z: zipfile.ZipFile, name: str, remaining_budget: int) -> Tuple[io.BytesIO, int]:
        """Read a ZIP CSV entry enforcing actual decompressed byte bounds."""
        cap = min(DataProcessor.MAX_ENTRY_SIZE, remaining_budget)
        chunks: List[bytes] = []
        total = 0
        with z.open(name, "r") as stream:
            while True:
                chunk = stream.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > DataProcessor.MAX_ENTRY_SIZE or total > cap:
                    raise HTTPException(status_code=400, detail="Decompression bomb detected")
                chunks.append(chunk)
        return io.BytesIO(b"".join(chunks)), total

    @staticmethod
    async def process_zip_export(
        file: UploadFile,
        raw_bytes: Optional[bytes] = None,
    ) -> Tuple[List[Dict], List[str]]:
        """
        Process a Letterboxd export ZIP file.
        Returns a merged list of movie data and any errors.

        CSV processing order matters — likes must be last so is_liked is never
        overwritten by a later ratings/diary pass.
        Order: ratings → watchlist → watched → diary → reviews → likes (always last)
        """
        if not (file.filename or "").endswith('.zip'):
            raise HTTPException(status_code=400, detail="Invalid file format. Please upload a ZIP file.")

        content = raw_bytes if raw_bytes is not None else await file.read()

        movies_map: Dict[str, Dict] = {} # Key: Title+Year, Value: Movie Data
        errors = []
        remaining = DataProcessor.MAX_TOTAL_UNCOMPRESSED
        rows_remaining = DataProcessor.MAX_CSV_ROWS

        try:
            with zipfile.ZipFile(io.BytesIO(content)) as z:
                file_list = z.namelist()

                def _load_csv(entry_name: str) -> List[Dict[str, str]]:
                    nonlocal remaining, rows_remaining
                    buf, used = DataProcessor._read_zip_entry(z, entry_name, remaining)
                    remaining -= used
                    rows = _read_csv_rows(buf, row_budget=rows_remaining)
                    rows_remaining -= len(rows)
                    return rows

                # 1. Process Ratings (Primary Signal)
                if 'ratings.csv' in file_list:
                    DataProcessor._process_ratings(_load_csv('ratings.csv'), movies_map)
                else:
                    errors.append("ratings.csv not found in ZIP")

                # 2. Process Watchlist (Plan to Watch)
                if 'watchlist.csv' in file_list:
                    DataProcessor._process_watchlist(_load_csv('watchlist.csv'), movies_map)

                # 3. Process Watched (History)
                if 'watched.csv' in file_list:
                    DataProcessor._process_watched(_load_csv('watched.csv'), movies_map)

                # 4. Process Diary (Accurate Watch Dates + rewatch count)
                if 'diary.csv' in file_list:
                    DataProcessor._process_diary(_load_csv('diary.csv'), movies_map)

                # 5. Process Reviews (optional)
                if 'reviews.csv' in file_list:
                    DataProcessor._process_reviews(_load_csv('reviews.csv'), movies_map)

                # 6. Process Likes — ALWAYS LAST so is_liked is never overwritten
                likes_file = next((f for f in file_list if 'likes/films.csv' in f or f == 'likes.csv'), None)
                if likes_file:
                    DataProcessor._process_likes(_load_csv(likes_file), movies_map)

        except HTTPException:
            raise
        except zipfile.BadZipFile:
            raise HTTPException(status_code=400, detail="Corrupt or invalid ZIP file")
        except Exception as e:
            logger.error(f"Error processing ZIP: {e}")
            raise HTTPException(status_code=500, detail="Failed to process export file")

        return list(movies_map.values()), errors

    # The ZIP path never went through CSVParser, so none of its validation ran
    # here: titles/reviews were unbounded and ratings were unchecked floats.
    # A hand-edited export with Rating=inf is accepted by Postgres `double
    # precision`, then reaches func.avg() in /users/me/profile and Starlette
    # renders JSON with allow_nan=False → permanent 500 on your own profile.
    # Same caps CSVParser has always used.
    MAX_TITLE = 500
    MAX_REVIEW = 5000

    @staticmethod
    def _title(row) -> str:
        raw = row.get('Name', '')
        return "" if _is_missing(raw) else str(raw).strip()[:DataProcessor.MAX_TITLE]

    @staticmethod
    def _year(row):
        raw = row.get('Year')
        if _is_missing(raw):
            return None
        try:
            fval = float(raw)
            if not math.isfinite(fval):
                return None
            year = int(fval)
        except (ValueError, TypeError):
            return None
        return year if 1800 <= year <= 2100 else None

    @staticmethod
    def _rating(row, col: str = 'Rating'):
        """0-5 or None (rejects NaN, +/-inf, and out-of-range values)."""
        raw = row.get(col)
        if _is_missing(raw):
            return None
        try:
            value = float(raw)
        except (ValueError, TypeError):
            return None
        return value if math.isfinite(value) and 0 <= value <= 5 else None

    @staticmethod
    def _review(value):
        return str(value)[:DataProcessor.MAX_REVIEW] if not _is_missing(value) else None

    @staticmethod
    def _get_key(row) -> str:
        raw_name = row.get('Name', '')
        if _is_missing(raw_name):
            return ""
        title = str(raw_name).strip()
        raw_year = row.get('Year', '')
        if _is_missing(raw_year):
            year = ''
        else:
            try:
                fval = float(raw_year)
                year = str(int(fval)) if math.isfinite(fval) else ''
            except (ValueError, TypeError):
                year = ''
        return f"{title}_{year}"

    @staticmethod
    def _raw_uri(raw_uri) -> Optional[str]:
        if _is_missing(raw_uri):
            return None
        s = str(raw_uri).strip()
        return s or None

    @staticmethod
    def _merge_uri_fields(target: Dict, row) -> None:
        if not target.get("letterboxd_uri"):
            norm = DataProcessor._normalize_uri(row.get('Letterboxd URI'))
            if norm:
                target["letterboxd_uri"] = norm
        if not target.get("raw_letterboxd_uri"):
            raw = DataProcessor._raw_uri(row.get('Letterboxd URI'))
            if raw:
                target["raw_letterboxd_uri"] = raw

    @staticmethod
    def _parse_date(date_str: Optional[str]):
        """Parse YYYY-MM-DD string to python date object"""
        if _is_missing(date_str):
            return None
        try:
            return datetime.strptime(str(date_str).strip(), '%Y-%m-%d').date()
        except ValueError:
            return None

    @staticmethod
    def _normalize_uri(raw_uri) -> Optional[str]:
        """Normalize a raw Letterboxd URI to canonical form. Returns None for short/unresolvable URLs."""
        if _is_missing(raw_uri):
            return None
        return CSVParser.normalize_letterboxd_uri(str(raw_uri))

    @staticmethod
    def _base_entry(row, **overrides) -> Dict:
        entry = {
            "title": DataProcessor._title(row),
            "year": DataProcessor._year(row),
            "letterboxd_uri": DataProcessor._normalize_uri(row.get('Letterboxd URI')),
            "raw_letterboxd_uri": DataProcessor._raw_uri(row.get('Letterboxd URI')),
            "rating": None,
            "watched_date": None,
            "review": None,
            "is_watchlist": False,
            "is_liked": False,
            "is_watched": True,
            "watch_count": 1,
        }
        entry.update(overrides)
        return entry

    @staticmethod
    def _process_ratings(rows: List[Dict], movies_map: Dict):
        for row in rows:
            key = DataProcessor._get_key(row)
            if not key:
                continue
            # ratings.csv 'Date' is rating date, not watch date; leave watched_date NULL.
            movies_map[key] = DataProcessor._base_entry(row, rating=DataProcessor._rating(row))

    @staticmethod
    def _process_watchlist(rows: List[Dict], movies_map: Dict):
        # Store CSV Date as watchlist_rank (1 = most recently added) to match RSS scrape ordering.
        ranks = DataProcessor._watchlist_ranks(rows)

        for idx, row in enumerate(rows):
            key = DataProcessor._get_key(row)
            if not key:
                continue

            if key not in movies_map:
                movies_map[key] = DataProcessor._base_entry(
                    row, is_watchlist=True, is_watched=False, watchlist_rank=ranks.get(idx)
                )
            else:
                movies_map[key]["is_watchlist"] = True
                movies_map[key]["watchlist_rank"] = ranks.get(idx)
                DataProcessor._merge_uri_fields(movies_map[key], row)

    @staticmethod
    def _watchlist_ranks(rows: List[Dict]) -> Dict[int, int]:
        """Watchlist rank per CSV row (1 = most recently added), breaking same-day ties by file tail."""
        indexed = list(range(len(rows)))
        order = sorted(
            indexed,
            key=lambda i: (
                (1, d, i)
                if (d := DataProcessor._parse_date(rows[i].get("Date"))) is not None
                else (0, date.min, i)
            ),
            reverse=True,
        )
        return {idx: rank for rank, idx in enumerate(order, 1)}

    @staticmethod
    def _process_likes(rows: List[Dict], movies_map: Dict):
        """Additive merge only — runs LAST so is_liked is never overwritten."""
        for row in rows:
            key = DataProcessor._get_key(row)
            if not key:
                continue

            if key in movies_map:
                movies_map[key]["is_liked"] = True
                DataProcessor._merge_uri_fields(movies_map[key], row)
            else:
                movies_map[key] = DataProcessor._base_entry(row, is_liked=True)

    @staticmethod
    def _process_watched(rows: List[Dict], movies_map: Dict):
        for row in rows:
            key = DataProcessor._get_key(row)
            if not key:
                continue

            if key in movies_map:
                movies_map[key]["is_watched"] = True
                DataProcessor._merge_uri_fields(movies_map[key], row)
            else:
                # watched.csv 'Date' is log date (not watch date), so leave watched_date NULL.
                movies_map[key] = DataProcessor._base_entry(row)

    @staticmethod
    def _process_diary(rows: List[Dict], movies_map: Dict):
        """Each row in diary.csv is one diary entry (subsequent entries bump watch_count)."""
        for row in rows:
            key = DataProcessor._get_key(row)
            if not key:
                continue

            # Use only 'Watched Date' (never diary log 'Date').
            watched_date = DataProcessor._parse_date(row.get('Watched Date'))

            if key in movies_map:
                movies_map[key]["is_watched"] = True
                if movies_map[key].get("diary_seen"):
                    movies_map[key]["watch_count"] = movies_map[key].get("watch_count", 1) + 1
                else:
                    movies_map[key]["diary_seen"] = True
                existing = movies_map[key].get("watched_date")
                if watched_date and (not existing or watched_date > existing):
                    movies_map[key]["watched_date"] = watched_date
                diary_rating = DataProcessor._rating(row)
                if diary_rating is not None and movies_map[key].get("rating") is None:
                    movies_map[key]["rating"] = diary_rating
                DataProcessor._merge_uri_fields(movies_map[key], row)
            else:
                movies_map[key] = DataProcessor._base_entry(
                    row, rating=DataProcessor._rating(row), watched_date=watched_date, diary_seen=True
                )

    @staticmethod
    def _process_reviews(rows: List[Dict], movies_map: Dict):
        for row in rows:
            key = DataProcessor._get_key(row)
            if not key:
                continue

            review_text = row.get('Review')
            if _is_missing(review_text):
                continue

            if key in movies_map:
                movies_map[key]["review"] = DataProcessor._review(review_text)
                DataProcessor._merge_uri_fields(movies_map[key], row)
            else:
                movies_map[key] = DataProcessor._base_entry(
                    row,
                    rating=DataProcessor._rating(row),
                    watched_date=DataProcessor._parse_date(row.get('Watched Date')),
                    review=DataProcessor._review(review_text),
                )
