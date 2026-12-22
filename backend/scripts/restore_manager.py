"""Restore VectorBox from a backup archive (PostgreSQL dump + Qdrant snapshot)."""
import argparse
import contextlib
import datetime
import logging
import os
import shutil
import subprocess
import zipfile
from pathlib import Path

import httpx

try:
    from scripts.backup_manager import COLLECTION_NAME, QDRANT_URL, parse_pg_config, validate_host, validate_pg_identifier
except ImportError:
    from backup_manager import COLLECTION_NAME, QDRANT_URL, parse_pg_config, validate_host, validate_pg_identifier

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)

STAMP = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
# One folder per run: with an earlier run's files left in a shared one, its older dump was the one restored.
TEMP_DIR = Path(f"/app/backups/temp_restore_{STAMP}")
PG_HOST, PG_PORT, PG_USER, PG_DB, _PG_PASSWORD = parse_pg_config()


def ensure_dirs():
    TEMP_DIR.mkdir(parents=True, exist_ok=True)


def cleanup_temp():
    if TEMP_DIR.exists():
        shutil.rmtree(TEMP_DIR)


def restore_postgres(sql_file, dry_run=False):
    """Load the dump into a new database and swap it in only once it is whole."""
    pg_host = validate_host(PG_HOST, "host")
    pg_user = validate_pg_identifier(PG_USER, "user")
    pg_db = validate_pg_identifier(PG_DB, "database")
    if dry_run:
        logger.info(f"[DRY-RUN] Would restore {sql_file.name} into {pg_db}")
        return True
    port_args = ["-p", str(int(PG_PORT))] if PG_PORT else []
    env = os.environ.copy()
    if "PGPASSWORD" not in env and _PG_PASSWORD:
        env["PGPASSWORD"] = _PG_PASSWORD
    psql = ["psql", "-X", "-q", "-h", pg_host, *port_args, "-U", pg_user, "-v", "ON_ERROR_STOP=1", "-o", os.devnull]
    fresh, previous = f"{pg_db}_restoring", f"{pg_db}_before_{STAMP}"

    def admin(*statements):
        commands = [arg for sql in statements for arg in ("-c", sql)]
        subprocess.run([*psql, "-d", "postgres", *commands], env=env, check=True)

    try:
        admin(f'DROP DATABASE IF EXISTS "{fresh}"', f'CREATE DATABASE "{fresh}"')
        _load_dump([*psql, "-d", fresh, "--single-transaction"], sql_file, env)
        try:
            admin(
                f'ALTER DATABASE "{pg_db}" WITH ALLOW_CONNECTIONS false',
                f"SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '{pg_db}'",
                f'ALTER DATABASE "{pg_db}" RENAME TO "{previous}"; ALTER DATABASE "{fresh}" RENAME TO "{pg_db}"',
            )
        except subprocess.CalledProcessError:
            admin(f'ALTER DATABASE "{pg_db}" WITH ALLOW_CONNECTIONS true')
            raise
    except subprocess.CalledProcessError as e:
        logger.error(f"Failed to restore Postgres, the live database is untouched: {e}")
        return False
    with contextlib.suppress(subprocess.CalledProcessError):
        admin(f'ALTER DATABASE "{previous}" WITH ALLOW_CONNECTIONS true')
    logger.info(f"Postgres restored. The previous data is kept as database {previous}; drop it once checked.")
    return True


def _load_dump(cmd, sql_file, env):
    proc = subprocess.Popen(cmd, env=env, stdin=subprocess.PIPE)
    try:
        with open(sql_file, "rb") as dump:
            for line in dump:
                # Written by pg_dump 17; the server is 15 and refuses the setting.
                if line.strip() != b"SET transaction_timeout = 0;":
                    proc.stdin.write(line)
        proc.stdin.close()
    except BrokenPipeError:
        pass  # psql stopped at an error: its exit code says so below
    if code := proc.wait():
        raise subprocess.CalledProcessError(code, cmd[0])


def upload_qdrant(snapshot_file):
    """Recover the snapshot into a collection of its own; return its name, or None."""
    name = f"{COLLECTION_NAME}_restored_{STAMP}"
    try:
        with open(snapshot_file, "rb") as f:
            httpx.post(
                f"{QDRANT_URL}/collections/{name}/snapshots/upload", params={"priority": "snapshot", "wait": "true"},
                files={"snapshot": (snapshot_file.name, f)}, timeout=600.0,
            ).raise_for_status()
        info = httpx.get(f"{QDRANT_URL}/collections/{name}", timeout=30.0)
        info.raise_for_status()
        points = info.json()["result"]["points_count"]
    except Exception as e:
        logger.error(f"Failed to load the Qdrant snapshot, the live collection is untouched: {e}")
        return None
    logger.info(f"Qdrant snapshot loaded as {name}: {points} points")
    return name if points else None


def switch_qdrant(name):
    """Point COLLECTION_NAME, an alias since movies_v2, at the restored collection."""
    try:
        aliases = httpx.get(f"{QDRANT_URL}/aliases", timeout=30.0).json()["result"]["aliases"]
        previous = next((a["collection_name"] for a in aliases if a["alias_name"] == COLLECTION_NAME), None)
        actions = [{"create_alias": {"collection_name": name, "alias_name": COLLECTION_NAME}}]
        if previous:
            actions.insert(0, {"delete_alias": {"alias_name": COLLECTION_NAME}})
        else:
            # A real collection under that name blocks the alias; its replacement is already loaded.
            httpx.delete(f"{QDRANT_URL}/collections/{COLLECTION_NAME}", timeout=60.0).raise_for_status()
        httpx.post(f"{QDRANT_URL}/collections/aliases", json={"actions": actions}, timeout=60.0).raise_for_status()
    except Exception as e:
        logger.error(f"Failed to switch Qdrant to {name}: {e}")
        return False
    logger.info(f"Qdrant restored. The previous collection was {previous}; delete it once checked.")
    return True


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
        if args.dry_run:
            restore_postgres(sql_files[0], dry_run=True)
            logger.info(f"[DRY-RUN] Would point '{COLLECTION_NAME}' at {qdrant_snapshots[0].name}")
            return
        # Both copies are loaded before either is swapped in, so a bad archive changes nothing.
        collection = upload_qdrant(qdrant_snapshots[0])
        if not (collection and restore_postgres(sql_files[0]) and switch_qdrant(collection)):
            raise SystemExit("Restore incomplete: see the errors above.")
        logger.info("Restore complete. Next: alembic upgrade head, flush Redis and restart the backend.")
    finally:
        cleanup_temp()


if __name__ == "__main__":
    main()
