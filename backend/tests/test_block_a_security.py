"""Hermetic regression tests for Block A security & infra hardening (M-1, L-4, cron)."""
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import limiter
from scripts import restore_manager


def _make_request(peer_host: str, headers: dict[str, str] | None = None):
    return SimpleNamespace(
        client=SimpleNamespace(host=peer_host, port=12345),
        headers=headers or {},
    )


# --- M-1: Trusted proxy IP resolution ----------------------------------------

def test_untrusted_peer_ignores_spoofed_proxy_headers():
    req = _make_request(
        "198.51.100.42",
        headers={
            "CF-Connecting-IP": "1.1.1.1",
            "X-Forwarded-For": "2.2.2.2",
        },
    )
    nets = limiter.parse_trusted_proxy_cidrs("172.16.0.0/12,127.0.0.0/8")
    assert limiter.client_ip(req, trusted_networks=nets) == "198.51.100.42"


def test_trusted_proxy_uses_cf_and_rightmost_untrusted_xff():
    nets = limiter.parse_trusted_proxy_cidrs("172.16.0.0/12,127.0.0.0/8")

    cf_req = _make_request(
        "172.18.0.5",
        headers={"CF-Connecting-IP": "203.0.113.9", "X-Forwarded-For": "9.9.9.9"},
    )
    assert limiter.client_ip(cf_req, trusted_networks=nets, prefer_xff=False) == "203.0.113.9"

    # Leftmost XFF hop can be forged by the client; rightmost untrusted hop is real.
    xff_req = _make_request(
        "172.18.0.5",
        headers={"X-Forwarded-For": "9.9.9.9, 198.51.100.7, 172.18.0.2"},
    )
    assert limiter.client_ip(xff_req, trusted_networks=nets, prefer_xff=False) == "198.51.100.7"


def test_trusted_proxy_prefer_xff_invalid_header_and_empty_cidrs():
    nets = limiter.parse_trusted_proxy_cidrs("172.16.0.0/12,not-a-cidr")
    assert len(nets) == 1

    prefer_req = _make_request(
        "172.18.0.5",
        headers={"CF-Connecting-IP": "203.0.113.9", "X-Forwarded-For": "198.51.100.7"},
    )
    assert limiter.client_ip(prefer_req, trusted_networks=nets, prefer_xff=True) == "198.51.100.7"

    bad_req = _make_request(
        "172.18.0.5",
        headers={"CF-Connecting-IP": "not-an-ip", "X-Forwarded-For": "bad-hop"},
    )
    assert limiter.client_ip(bad_req, trusted_networks=nets) == "172.18.0.5"

    empty_nets = limiter.parse_trusted_proxy_cidrs("")
    assert limiter.client_ip(cf_req := _make_request("172.18.0.5", {"CF-Connecting-IP": "203.0.113.9"}), trusted_networks=empty_nets) == "172.18.0.5"


# --- L-4: Restore script identifier & zip extraction hardening ----------------

@pytest.mark.parametrize(
    "bad_ident",
    [
        "vectorbox'; DROP TABLE users;--",
        "bad space",
        "a;b",
        "1starts_with_digit",
        "",
    ],
)
def test_validate_pg_identifier_rejects_unsafe_values(bad_ident):
    with pytest.raises(ValueError):
        restore_manager.validate_pg_identifier(bad_ident, "database")


def test_restore_refuses_an_unsafe_database_name_before_running_anything(monkeypatch, tmp_path):
    """The name goes quoted into ALTER DATABASE, so only the allowlist stands between it and SQL.

    Until 2026-12-22 this checked the text of a psql command that was itself a syntax error; that
    the restore works is now tested against Postgres in test_restore_integration.py.
    """
    monkeypatch.setattr(restore_manager, "PG_DB", 'vectorbox"; DROP DATABASE postgres;--')
    monkeypatch.setattr(restore_manager.subprocess, "run", lambda *a, **k: pytest.fail("ran a command"))
    with pytest.raises(ValueError):
        restore_manager.restore_postgres(tmp_path / "dump.sql")


def test_safe_extract_zip_blocks_zip_slip(tmp_path):
    evil_zip = tmp_path / "evil.zip"
    with zipfile.ZipFile(evil_zip, "w") as zf:
        zf.writestr("../escape.txt", "pwn")

    dest = tmp_path / "out"
    dest.mkdir()
    with pytest.raises(ValueError, match="traversal"):
        restore_manager.safe_extract_zip(evil_zip, dest)

    good_zip = tmp_path / "good.zip"
    with zipfile.ZipFile(good_zip, "w") as zf:
        zf.writestr("postgres_dump_test.sql", "-- ok")

    restore_manager.safe_extract_zip(good_zip, dest)
    assert (dest / "postgres_dump_test.sql").read_text(encoding="utf-8") == "-- ok"


# --- Nightly anonymous cleanup scheduler gating -------------------------------

def test_scheduler_registers_anonymous_cleanup_only_in_production(monkeypatch):
    import scheduler

    added_ids: list[str] = []

    class FakeScheduler:
        def add_job(self, func, trigger, id, **kwargs):
            added_ids.append(id)

        def start(self):
            pass

    monkeypatch.setattr(scheduler, "scheduler", FakeScheduler())
    monkeypatch.setenv("ENVIRONMENT", "development")
    scheduler.start_scheduler()
    assert "cleanup_anonymous_users" not in added_ids

    added_ids.clear()
    monkeypatch.setenv("ENVIRONMENT", "production")
    scheduler.start_scheduler()
    assert "cleanup_anonymous_users" in added_ids
