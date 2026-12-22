"""Backup manager for VectorBox (Qdrant snapshot, PostgreSQL dump, optional Redis JSON)."""
import contextlib
import datetime
import json
import logging
import os
import re
import shutil
import subprocess
import time
import zipfile
from pathlib import Path
from urllib.parse import unquote, urlparse

import httpx

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)

BACKUP_DIR = Path("/app/backups")
TIMESTAMP = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
TEMP_DIR = BACKUP_DIR / "temp"
_PG_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_$-]{0,62}$")
_HOST_RE = re.compile(r"^[A-Za-z0-9._:-]{1,253}$")
COLLECTION_NAME = "movies"


def validate_pg_identifier(value: str, label: str = "identifier") -> str:
    """Validate a PostgreSQL database or role identifier against a strict allowlist."""
    cleaned = (value or "").strip()
    if not _PG_IDENT_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid Postgres {label}: {value!r}")
    return cleaned


def validate_host(value: str, label: str = "host") -> str:
    """Validate a PostgreSQL hostname or IP literal."""
    cleaned = (value or "").strip()
    if not _HOST_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid Postgres {label}: {value!r}")
    return cleaned


def parse_pg_config():
    """Extract (host, port, user, db, password) from env with DATABASE_URL fallback."""
    pg_host = os.getenv("POSTGRES_HOST", "vectorbox-postgres")
    pg_port = os.getenv("POSTGRES_PORT")
    pg_user = os.getenv("POSTGRES_USER", "postgres")
    pg_db = os.getenv("POSTGRES_DB", "vectorbox")
    pg_password = os.getenv("PGPASSWORD") or os.getenv("POSTGRES_PASSWORD")
    raw_url = os.getenv("DATABASE_URL", "")
    if raw_url and "://" in raw_url:
        parsed = urlparse(raw_url)
        pg_user = unquote(parsed.username) if parsed.username else pg_user
        pg_password = unquote(parsed.password) if (parsed.password and not pg_password) else pg_password
        pg_host = parsed.hostname or pg_host
        pg_port = str(parsed.port) if parsed.port else pg_port
        path_db = (parsed.path or "").lstrip("/").split("?")[0]
        pg_db = path_db or pg_db
    return pg_host, pg_port, pg_user, pg_db, pg_password


QDRANT_HOST = os.getenv("QDRANT_HOST", "vectorbox-qdrant")
QDRANT_URL = os.getenv("QDRANT_URL", f"http://{QDRANT_HOST}:6333").rstrip("/")
PG_HOST, PG_PORT, PG_USER, PG_DB, _PG_PASSWORD = parse_pg_config()
REDIS_HOST = os.getenv("REDIS_HOST", "vectorbox-redis")
REDIS_PORT = int(os.getenv("REDIS_PORT", "6379"))


def ensure_dirs():
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    TEMP_DIR.mkdir(parents=True, exist_ok=True)


def cleanup_temp():
    if TEMP_DIR.exists():
        shutil.rmtree(TEMP_DIR)


def backup_qdrant():
    create_url = f"{QDRANT_URL}/collections/{COLLECTION_NAME}/snapshots"
    resp = httpx.post(create_url, timeout=120.0)
    resp.raise_for_status()
    snapshot_name = resp.json()["result"]["name"]
    save_path = TEMP_DIR / f"qdrant_snapshot_{TIMESTAMP}.snapshot"
    try:
        with httpx.stream("GET", f"{create_url}/{snapshot_name}", timeout=300.0) as r:
            r.raise_for_status()
            with open(save_path, "wb") as f:
                for chunk in r.iter_bytes(chunk_size=1 << 20):
                    f.write(chunk)
    finally:
        # Qdrant keeps every snapshot it makes: five of them held 1 GB of its volume (2026-12-22).
        with contextlib.suppress(httpx.HTTPError):
            httpx.delete(f"{create_url}/{snapshot_name}", timeout=60.0)
    return save_path


def backup_postgres():
    pg_host = validate_host(PG_HOST, "host")
    pg_user = validate_pg_identifier(PG_USER, "user")
    pg_db = validate_pg_identifier(PG_DB, "database")
    dump_path = TEMP_DIR / f"postgres_dump_{TIMESTAMP}.sql"
    env = os.environ.copy()
    if "PGPASSWORD" not in env and _PG_PASSWORD:
        env["PGPASSWORD"] = _PG_PASSWORD
    cmd = ["pg_dump", "-h", pg_host, *(["-p", str(int(PG_PORT))] if PG_PORT else []), "-U", pg_user, "-d", pg_db, "-f", str(dump_path)]
    try:
        subprocess.run(cmd, env=env, check=True, capture_output=True, text=True)
        return dump_path
    except subprocess.CalledProcessError as e:
        logger.error(f"pg_dump failed: {e.stderr}")
        raise


def backup_redis():
    try:
        import redis as redis_client

        r = redis_client.from_url(os.getenv("REDIS_URL", "redis://localhost:6379"))
        r.bgsave()
        time.sleep(2)
        backup_data = {}
        for key in r.scan_iter("*"):
            try:
                ttl = r.ttl(key)
                if ttl == -1 or ttl > 3600:
                    if val := r.get(key):
                        backup_data[key.decode("utf-8")] = val.decode("utf-8", errors="ignore")
            except Exception:
                pass
        path = TEMP_DIR / "redis_backup.json"
        path.write_text(json.dumps(backup_data), encoding="utf-8")
        return path
    except Exception as e:
        logger.warning(f"Redis backup skipped: {e}")
        return None


def create_archive(files):
    zip_path = BACKUP_DIR / f"vectorbox_backup_{TIMESTAMP}.zip"
    # Named .zip only once whole: a cut-off archive would count as a backup and rotate a good one out.
    partial = zip_path.with_suffix(".partial")
    with zipfile.ZipFile(partial, "w", zipfile.ZIP_DEFLATED) as zipf:
        for file in files:
            zipf.write(file, arcname=file.name)
    partial.replace(zip_path)
    logger.info(f"Created {zip_path.name} ({zip_path.stat().st_size / 1024 / 1024:.2f} MB)")
    return zip_path


def rotate_backups(keep_count: int = 5):
    backups = sorted(BACKUP_DIR.glob("vectorbox_backup_*.zip"), key=os.path.getmtime, reverse=True)
    for old in backups[keep_count:]:
        os.remove(old)


def main():
    ensure_dirs()
    try:
        files = [backup_qdrant(), backup_postgres()]
        if redis_file := backup_redis():
            files.append(redis_file)
        create_archive(files)
        rotate_backups()
        logger.info("Backup complete.")
    except Exception as e:
        logger.error(f"Backup failed: {e}")
        raise SystemExit(1)
    finally:
        cleanup_temp()


if __name__ == "__main__":
    main()
