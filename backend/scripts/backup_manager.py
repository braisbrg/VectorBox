import os
import re
import shutil
import datetime
import subprocess
import requests
import glob
import zipfile
import logging
from pathlib import Path
from urllib.parse import unquote, urlparse

# Configure Logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

# Config
BACKUP_DIR = Path("/app/backups")
TIMESTAMP = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
TEMP_DIR = BACKUP_DIR / "temp"
_PG_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_$-]{0,62}$")
_HOST_RE = re.compile(r"^[A-Za-z0-9._:-]{1,253}$")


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
REDIS_PORT = int(os.getenv("REDIS_PORT", "6379"))

def ensure_dirs():
    if not BACKUP_DIR.exists():
        BACKUP_DIR.mkdir(parents=True)
    if not TEMP_DIR.exists():
        TEMP_DIR.mkdir(parents=True)

def cleanup_temp():
    if TEMP_DIR.exists():
        shutil.rmtree(TEMP_DIR)
        logger.info("Temporary files cleaned up.")

def backup_qdrant():
    """Trigger snapshot and download"""
    logger.info("Step A: Creating Qdrant Snapshot...")
    
    # 1. Create Snapshot
    try:
        create_url = f"{QDRANT_URL}/collections/{COLLECTION_NAME}/snapshots"
        resp = requests.post(create_url, timeout=120)
        resp.raise_for_status()
        data = resp.json()
        snapshot_name = data["result"]["name"]
        logger.info(f"Qdrant snapshot created: {snapshot_name}")
        
        # 2. Download Snapshot
        download_url = f"{QDRANT_URL}/collections/{COLLECTION_NAME}/snapshots/{snapshot_name}"
        save_path = TEMP_DIR / f"qdrant_snapshot_{TIMESTAMP}.snapshot"
        
        with requests.get(download_url, stream=True, timeout=300) as r:
            r.raise_for_status()
            with open(save_path, 'wb') as f:
                for chunk in r.iter_content(chunk_size=8192):
                    f.write(chunk)
                    
        logger.info(f"Qdrant snapshot downloaded: {save_path.name}")
        return save_path
        
    except Exception as e:
        logger.error(f"Failed to backup Qdrant: {e}")
        raise

def backup_postgres():
    """Run pg_dump"""
    logger.info("Step B: Dumping Postgres Database...")

    if not _HOST_RE.fullmatch((PG_HOST or "").strip()):
        raise ValueError(f"Invalid Postgres host: {PG_HOST!r}")
    if not _PG_IDENT_RE.fullmatch((PG_USER or "").strip()):
        raise ValueError(f"Invalid Postgres user: {PG_USER!r}")
    if not _PG_IDENT_RE.fullmatch((PG_DB or "").strip()):
        raise ValueError(f"Invalid Postgres database: {PG_DB!r}")

    dump_path = TEMP_DIR / f"postgres_dump_{TIMESTAMP}.sql"
    
    # Ensure PGPASSWORD is set
    env = os.environ.copy()
    if "PGPASSWORD" not in env and _PG_PASSWORD:
        env["PGPASSWORD"] = _PG_PASSWORD
    
    cmd = [
        "pg_dump",
        "-h", PG_HOST.strip(),
        *(["-p", str(int(PG_PORT))] if PG_PORT else []),
        "-U", PG_USER.strip(),
        "-d", PG_DB.strip(),
        "-f", str(dump_path)
    ]
    
    try:
        res = subprocess.run(cmd, env=env, check=True, capture_output=True, text=True)
        logger.info(f"Postgres dump created: {dump_path.name}")
        return dump_path
    except subprocess.CalledProcessError as e:
        logger.error(f"Failed to dump Postgres: {e.stderr}")
        # Explicitly check for tool existence
        try:
            subprocess.run(["pg_dump", "--version"], check=True, capture_output=True)
        except FileNotFoundError:
             logger.error("CRITICAL: pg_dump utility not found. Install postgresql-client in Dockerfile.")
        raise

def backup_redis():
    """Trigger Redis BGSAVE and copy important keys as JSON"""
    logger.info("Step C: Backing up Redis...")
    try:
        import redis as redis_client
        import time
        import json
        
        redis_url = os.getenv("REDIS_URL", "redis://localhost:6379")
        r = redis_client.from_url(redis_url)
        
        # Trigger BGSAVE y esperar a que complete
        r.bgsave()
        time.sleep(2)
        
        # Guardar las keys más importantes como JSON
        # (las keys de Redis son caché regenerable, no datos críticos)
        backup_data = {}
        for key in r.scan_iter("*"):
            try:
                key_str = key.decode('utf-8')
                ttl = r.ttl(key)
                # Solo respaldar keys sin TTL o con TTL > 1hora
                # (evitar caché temporal)
                if ttl == -1 or ttl > 3600:
                    val = r.get(key)
                    if val:
                        backup_data[key_str] = val.decode('utf-8', errors='ignore')
            except Exception:
                pass
        
        redis_backup_path = TEMP_DIR / "redis_backup.json"
        with open(redis_backup_path, 'w') as f:
            json.dump(backup_data, f)
        
        logger.info(f"Redis backup created: {redis_backup_path.name} "
                    f"({len(backup_data)} keys)")
        return redis_backup_path
    except Exception as e:
        logger.warning(f"Redis backup skipped: {e}")
        return None  # Non-fatal — Redis is regenerable

def create_archive(files):
    """Zip files together"""
    logger.info("Step D: Creating Final Archive...")
    
    zip_name = f"vectorbox_backup_{TIMESTAMP}.zip"
    zip_path = BACKUP_DIR / zip_name
    
    with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED) as zipf:
        for file in files:
            zipf.write(file, arcname=file.name)
            
    logger.info(f"Backup archive created: {zip_name} ({zip_path.stat().st_size / 1024 / 1024:.2f} MB)")
    return zip_path

def rotate_backups():
    """Keep only last 5 backups"""
    logger.info("Step E: Rotating Backups...")
    
    # Get all backups, sort by modification time (newest first)
    backups = sorted(BACKUP_DIR.glob("vectorbox_backup_*.zip"), key=os.path.getmtime, reverse=True)
    
    keep_count = 5
    if len(backups) > keep_count:
        to_delete = backups[keep_count:]
        for backup in to_delete:
            logger.info(f"Deleting old backup: {backup.name}")
            os.remove(backup)
    else:
        logger.info("Rotation not needed (<= 5 backups).")

def main():
    logger.info("Starting Backup Manager 1.0")
    ensure_dirs()
    
    try:
        qdrant_file = backup_qdrant()
        pg_file = backup_postgres()
        redis_file = backup_redis()
        
        files = [qdrant_file, pg_file]
        if redis_file:
            files.append(redis_file)
            
        create_archive(files)
        
        rotate_backups()
        
        logger.info("Backup Pipeline Completed Successfully! ✅")
        
    except Exception as e:
        logger.error(f"Backup Pipeline Failed! ❌ Error: {e}")
        exit(1)
    finally:
        cleanup_temp()

if __name__ == "__main__":
    main()
