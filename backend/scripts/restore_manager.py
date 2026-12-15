import os
import re
import shutil
import argparse
import subprocess
import requests
import glob
import zipfile
import logging
from pathlib import Path
from urllib.parse import unquote, urlparse
import time

# Configure Logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

# Config
TEMP_DIR = Path("/app/backups/temp_restore")
_PG_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_$-]{0,62}$")
_HOST_RE = re.compile(r"^[A-Za-z0-9._:-]{1,253}$")


def validate_pg_identifier(value: str, label: str = "identifier") -> str:
    """Validate a PostgreSQL database or role identifier against strict allowlist rules."""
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


def _parse_pg_config():
    """Extract (host, port, user, db, password) from env with DATABASE_URL fallback."""
    pg_host = os.getenv("POSTGRES_HOST", "vectorbox-postgres")
    pg_port = os.getenv("POSTGRES_PORT")
    pg_user = os.getenv("POSTGRES_USER", "postgres")
    pg_db = os.getenv("POSTGRES_DB", "vectorbox")
    pg_password = os.getenv("PGPASSWORD") or os.getenv("POSTGRES_PASSWORD")

    raw_url = os.getenv("DATABASE_URL", "")
    if raw_url and "://" in raw_url:
        parsed = urlparse(raw_url)
        if parsed.username:
            pg_user = unquote(parsed.username)
        if parsed.password and not pg_password:
            pg_password = unquote(parsed.password)
        if parsed.hostname:
            pg_host = parsed.hostname
        if parsed.port:
            pg_port = str(parsed.port)
        path_db = (parsed.path or "").lstrip("/").split("?")[0]
        if path_db:
            pg_db = path_db
    return pg_host, pg_port, pg_user, pg_db, pg_password


# Service Config
QDRANT_HOST = os.getenv("QDRANT_HOST", "vectorbox-qdrant")
QDRANT_URL = os.getenv("QDRANT_URL", f"http://{QDRANT_HOST}:6333").rstrip("/")
COLLECTION_NAME = "movies"

PG_HOST, PG_PORT, PG_USER, PG_DB, _PG_PASSWORD = _parse_pg_config()
REDIS_HOST = os.getenv("REDIS_HOST", "vectorbox-redis")

def ensure_dirs():
    if not TEMP_DIR.exists():
        TEMP_DIR.mkdir(parents=True)

def cleanup_temp():
    if TEMP_DIR.exists():
        shutil.rmtree(TEMP_DIR)
        logger.info("Temporary files cleaned up.")

def restore_postgres(sql_file, dry_run=False):
    logger.info("Restoring Postgres database...")
    pg_host = validate_host(PG_HOST, "host")
    pg_user = validate_pg_identifier(PG_USER, "user")
    pg_db = validate_pg_identifier(PG_DB, "database")
    port_args = ["-p", str(int(PG_PORT))] if PG_PORT else []

    if dry_run:
        logger.info(f"[DRY-RUN] Will terminate existing connections on {pg_db} and replay {sql_file.name}")
        return True

    env = os.environ.copy()
    if "PGPASSWORD" not in env and _PG_PASSWORD:
        env["PGPASSWORD"] = _PG_PASSWORD

    # 1. Terminate existing connections using psql variable escaping (never SQL interpolation)
    kill_cmd = [
        "psql",
        "-h", pg_host,
        *port_args,
        "-U", pg_user,
        "-d", "postgres",
        "-v", "ON_ERROR_STOP=1",
        "-v", f"target_db={pg_db}",
        "-c", "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = :'target_db' AND pid <> pg_backend_pid();",
    ]
    try:
        subprocess.run(kill_cmd, env=env, check=True, stdout=subprocess.DEVNULL)
        logger.info("Terminated existing Postgres connections.")
    except subprocess.CalledProcessError as e:
        logger.error(f"Failed to terminate connections: {e}")

    # 2. Replay SQL dump
    restore_cmd = [
        "psql",
        "-h", pg_host,
        *port_args,
        "-U", pg_user,
        "-d", pg_db,
        "-f", str(sql_file),
    ]
    try:
        subprocess.run(restore_cmd, env=env, check=True)
        logger.info("Postgres restoration completed.")
        return True
    except subprocess.CalledProcessError as e:
        logger.error(f"Failed to restore Postgres: {e}")
        return False

def restore_qdrant(snapshot_file, dry_run=False):
    logger.info("Restoring Qdrant vectors...")
    if dry_run:
        logger.info(f"[DRY-RUN] Will delete collection '{COLLECTION_NAME}' and upload snapshot {snapshot_file.name}")
        return True

    # 1. Delete existing collection
    delete_url = f"{QDRANT_URL}/collections/{COLLECTION_NAME}"
    try:
        resp = requests.delete(delete_url, timeout=60)
        # Even if 404, we proceed. It might not exist.
        if resp.status_code not in (200, 404):
            logger.warning(f"Failed to delete existing collection. Status: {resp.status_code}")
    except Exception as e:
        logger.warning(f"Could not reach Qdrant to delete collection: {e}")

    # Wait a sec
    time.sleep(1)

    # 2. Upload snapshot
    upload_url = f"{QDRANT_URL}/collections/{COLLECTION_NAME}/snapshots/upload"
    try:
        with open(snapshot_file, 'rb') as f:
            files = {'snapshot': (snapshot_file.name, f)}
            resp = requests.post(upload_url, files=files, timeout=300)
            resp.raise_for_status()
        logger.info("Qdrant restoration completed.")
        return True
    except Exception as e:
        logger.error(f"Failed to restore Qdrant: {e}")
        return False

def restore_redis(rdb_file, dry_run=False):
    logger.info("Restoring Redis cache...")
    if dry_run:
        logger.info(f"[DRY-RUN] Will copy {rdb_file.name} to redis container and restart it")
        return True

    # Copy the rdb directly back to the volume via docker cp
    try:
        subprocess.run([
            "docker", "cp",
            str(rdb_file),
            "vectorbox-redis:/data/dump.rdb"
        ], check=True)
        
        # Redis needs to restart to load dump.rdb
        logger.info("Restarting Redis container...")
        subprocess.run(["docker", "restart", "vectorbox-redis"], check=True)
        logger.info("Redis restoration completed.")
        return True
    except subprocess.CalledProcessError as e:
        logger.error(f"Failed to restore Redis: {e}")
        return False


def safe_extract_zip(zip_path: Path, dest_dir: Path) -> None:
    """Extract zip members into `dest_dir`, blocking Zip Slip traversal."""
    root = dest_dir.resolve()
    with zipfile.ZipFile(zip_path, "r") as zipf:
        for member in zipf.infolist():
            member_path = Path(member.filename)
            if member_path.is_absolute():
                raise ValueError(f"Unsafe absolute path in backup archive: {member.filename!r}")
            target = (root / member_path).resolve()
            if not target.is_relative_to(root):
                raise ValueError(f"Path traversal blocked in backup archive: {member.filename!r}")
        zipf.extractall(root)


def main():
    parser = argparse.ArgumentParser(description="Restore VectorBox from a backup archive.")
    parser.add_argument("backup_zip", type=str, help="Path to the backup ZIP file to restore.")
    parser.add_argument("--dry-run", action="store_true", help="List what would be restored without doing it")
    
    args = parser.parse_args()
    zip_path = Path(args.backup_zip)
    
    if not zip_path.exists():
        logger.error(f"Backup file not found: {zip_path}")
        exit(1)
        
    ensure_dirs()
    
    try:
        logger.info(f"Extracting backup archive: {zip_path.name}")
        safe_extract_zip(zip_path, TEMP_DIR)
            
        sql_files = list(TEMP_DIR.glob("postgres_dump_*.sql"))
        qdrant_snapshots = list(TEMP_DIR.glob("qdrant_snapshot_*.snapshot"))
        redis_dumps = list(TEMP_DIR.glob("redis_dump_*.rdb"))
        
        if not sql_files or not qdrant_snapshots:
            logger.error("Invalid backup archive: missing PostgreSQL or Qdrant dump.")
            exit(1)
            
        sql_file = sql_files[0]
        qdrant_snapshot = qdrant_snapshots[0]
        redis_dump = redis_dumps[0] if redis_dumps else None
        
        pg_status = restore_postgres(sql_file, args.dry_run)
        qd_status = restore_qdrant(qdrant_snapshot, args.dry_run)
        rd_status = False
        
        if redis_dump:
            rd_status = restore_redis(redis_dump, args.dry_run)
            
        # Summary
        logger.info("====================================")
        logger.info("Restore Summary:")
        logger.info(f"Postgres: {'✅ restored' if pg_status else '❌ failed'}")
        logger.info(f"Qdrant: {'✅ restored' if qd_status else '❌ failed'}")
        if redis_dump:
            logger.info(f"Redis: {'✅ restored' if rd_status else '❌ failed'}")
        else:
            logger.info("Redis: ⚠️ skipped (no dump found)")
            
        if pg_status and qd_status:
            logger.info("Restore complete ✅")
        else:
            logger.warning("Restore finished with errors ❌")
            
    except Exception as e:
        logger.error(f"Restore pipeline failed: {e}")
        exit(1)
    finally:
        if not args.dry_run:
            cleanup_temp()

if __name__ == "__main__":
    main()
