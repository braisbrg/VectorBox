"""Restore VectorBox from a backup archive (PostgreSQL dump + Qdrant snapshot)."""
import argparse
import logging
import os
import shutil
import subprocess
import time
import zipfile
from pathlib import Path

import httpx

try:
    from scripts.backup_manager import COLLECTION_NAME, QDRANT_URL, parse_pg_config, validate_host, validate_pg_identifier
except ImportError:
    from backup_manager import COLLECTION_NAME, QDRANT_URL, parse_pg_config, validate_host, validate_pg_identifier

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)

TEMP_DIR = Path("/app/backups/temp_restore")
PG_HOST, PG_PORT, PG_USER, PG_DB, _PG_PASSWORD = parse_pg_config()


def ensure_dirs():
    TEMP_DIR.mkdir(parents=True, exist_ok=True)


def cleanup_temp():
    if TEMP_DIR.exists():
        shutil.rmtree(TEMP_DIR)


def restore_postgres(sql_file, dry_run=False):
    pg_host = validate_host(PG_HOST, "host")
    pg_user = validate_pg_identifier(PG_USER, "user")
    pg_db = validate_pg_identifier(PG_DB, "database")
    port_args = ["-p", str(int(PG_PORT))] if PG_PORT else []
    if dry_run:
        logger.info(f"[DRY-RUN] Would restore {sql_file.name} into {pg_db}")
        return True
    env = os.environ.copy()
    if "PGPASSWORD" not in env and _PG_PASSWORD:
        env["PGPASSWORD"] = _PG_PASSWORD
    kill_cmd = [
        "psql", "-h", pg_host, *port_args, "-U", pg_user, "-d", "postgres",
        "-v", "ON_ERROR_STOP=1", "-v", f"target_db={pg_db}",
        "-c", "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = :'target_db' AND pid <> pg_backend_pid();",
    ]
    try:
        subprocess.run(kill_cmd, env=env, check=True, stdout=subprocess.DEVNULL)
    except subprocess.CalledProcessError as e:
        logger.error(f"Failed to terminate connections: {e}")
    try:
        subprocess.run(["psql", "-h", pg_host, *port_args, "-U", pg_user, "-d", pg_db, "-f", str(sql_file)], env=env, check=True)
        return True
    except subprocess.CalledProcessError as e:
        logger.error(f"Failed to restore Postgres: {e}")
        return False


def restore_qdrant(snapshot_file, dry_run=False):
    if dry_run:
        logger.info(f"[DRY-RUN] Would recreate '{COLLECTION_NAME}' from {snapshot_file.name}")
        return True
    try:
        resp = httpx.delete(f"{QDRANT_URL}/collections/{COLLECTION_NAME}", timeout=60.0)
        if resp.status_code not in (200, 404):
            logger.warning(f"Delete collection returned HTTP {resp.status_code}")
    except Exception as e:
        logger.warning(f"Could not delete collection: {e}")
    time.sleep(1)
    try:
        with open(snapshot_file, "rb") as f:
            resp = httpx.post(f"{QDRANT_URL}/collections/{COLLECTION_NAME}/snapshots/upload", files={"snapshot": (snapshot_file.name, f)}, timeout=300.0)
            resp.raise_for_status()
        return True
    except Exception as e:
        logger.error(f"Failed to restore Qdrant: {e}")
        return False


def safe_extract_zip(zip_path: Path, dest_dir: Path) -> None:
    """Extract zip members into `dest_dir`, blocking Zip Slip traversal."""
    root = dest_dir.resolve()
    with zipfile.ZipFile(zip_path, "r") as zipf:
        for member in zipf.infolist():
            member_path = Path(member.filename)
            if member_path.is_absolute():
                raise ValueError(f"Unsafe absolute path in backup archive: {member.filename!r}")
            if not (root / member_path).resolve().is_relative_to(root):
                raise ValueError(f"Path traversal blocked in backup archive: {member.filename!r}")
        zipf.extractall(root)


def main():
    parser = argparse.ArgumentParser(description="Restore VectorBox from a backup archive.")
    parser.add_argument("backup_zip", type=str)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    zip_path = Path(args.backup_zip)
    if not zip_path.exists():
        raise SystemExit(f"Backup file not found: {zip_path}")
    ensure_dirs()
    try:
        safe_extract_zip(zip_path, TEMP_DIR)
        sql_files = list(TEMP_DIR.glob("postgres_dump_*.sql"))
        qdrant_snapshots = list(TEMP_DIR.glob("qdrant_snapshot_*.snapshot"))
        if not sql_files or not qdrant_snapshots:
            raise SystemExit("Invalid backup archive: missing PostgreSQL or Qdrant dump.")
        pg_ok = restore_postgres(sql_files[0], args.dry_run)
        qd_ok = restore_qdrant(qdrant_snapshots[0], args.dry_run)
        logger.info(f"Restore summary: postgres={pg_ok} qdrant={qd_ok}")
    finally:
        if not args.dry_run:
            cleanup_temp()


if __name__ == "__main__":
    main()
