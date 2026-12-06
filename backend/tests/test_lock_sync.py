"""Verify critical installed packages match pins in backend/requirements.lock."""

import importlib.metadata
import re
from pathlib import Path

import pytest

_PIN_RE = re.compile(r"^([a-zA-Z0-9._-]+)(?:\[[^\]]+\])?==([^\s\\]+)")
_TRACKED_PACKAGES = (
    "dnspython",
    "soupsieve",
    "cryptography",
    "pyjwt",
    "itsdangerous",
    "fastapi",
    "sqlalchemy",
)


def _parse_lock_pins(lock_path: Path) -> dict[str, str]:
    pins: dict[str, str] = {}
    for line in lock_path.read_text(encoding="utf-8").splitlines():
        m = _PIN_RE.match(line.strip())
        if m:
            pins[m.group(1).lower()] = m.group(2)
    return pins


@pytest.mark.parametrize("package", _TRACKED_PACKAGES)
def test_installed_package_matches_requirements_lock(package: str):
    lock_path = Path(__file__).resolve().parent.parent / "requirements.lock"
    pins = _parse_lock_pins(lock_path)
    assert package in pins, f"{package} missing from {lock_path}"
    expected = pins[package]
    installed = importlib.metadata.version(package)
    assert installed == expected, (
        f"{package} mismatch: installed={installed}, requirements.lock={expected} "
        "(rebuild backend image with `docker compose build backend`)"
    )
