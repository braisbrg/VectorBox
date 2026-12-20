"""
Rate Limiter Configuration
Uses Redis backend for distributed rate limiting across workers.

Resolves the real client IP from CF-Connecting-IP / X-Forwarded-For ONLY when
the immediate TCP peer (`request.client.host`) belongs to `TRUSTED_PROXY_CIDRS`,
blocking direct header spoofing from untrusted callers.
"""
import ipaddress
import logging
import os
import sys
from typing import Optional

from slowapi import Limiter
from slowapi.util import get_remote_address
from starlette.requests import Request

logger = logging.getLogger(__name__)

REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379")

_ENVIRONMENT = os.getenv("ENVIRONMENT", "development" if "pytest" in sys.modules else "production").strip().lower()
_IS_PRODUCTION = _ENVIRONMENT not in ("development", "test")
_IS_TESTING = os.getenv("TESTING_MODE", "False").lower() in ("true", "1", "yes")

# Only allow the limiter to be disabled in development. config.py raises a
# RuntimeError at import time if TESTING_MODE is truthy in production, so this
# is a belt-and-braces safety net.
_LIMITER_ENABLED = _IS_PRODUCTION or not _IS_TESTING

_DEFAULT_TRUSTED_PROXY_CIDRS = "127.0.0.0/8,::1/128,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16"
IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network


def parse_trusted_proxy_cidrs(raw: str) -> tuple[IPNetwork, ...]:
    """Parse comma-separated CIDRs/IPs; skip malformed entries with a warning."""
    networks: list[IPNetwork] = []
    for part in (raw or "").split(","):
        token = part.strip()
        if not token:
            continue
        try:
            networks.append(ipaddress.ip_network(token, strict=False))
        except ValueError:
            logger.warning("Ignoring invalid TRUSTED_PROXY_CIDRS entry: %r", token)
    return tuple(networks)


_TRUSTED_PROXY_NETWORKS = parse_trusted_proxy_cidrs(
    os.getenv("TRUSTED_PROXY_CIDRS", _DEFAULT_TRUSTED_PROXY_CIDRS)
)
_PREFER_XFF = os.getenv("CLIENT_IP_PREFER_XFF", "False").strip().lower() in ("true", "1", "yes")


def _valid_ip(raw: Optional[str]) -> Optional[str]:
    """Return canonical IP string if `raw` parses as an IPv4/IPv6 address, else None."""
    if not raw:
        return None
    try:
        return str(ipaddress.ip_address(raw.strip()))
    except ValueError:
        return None


def _is_trusted_proxy(ip_str: Optional[str], networks: tuple[IPNetwork, ...]) -> bool:
    """True when `ip_str` parses cleanly and falls inside one of `networks`."""
    if not ip_str or not networks:
        return False
    try:
        addr = ipaddress.ip_address(ip_str.strip())
    except ValueError:
        return False
    return any(addr in net for net in networks)


def _extract_xff_client(xff: Optional[str], networks: tuple[IPNetwork, ...]) -> Optional[str]:
    """Return the rightmost untrusted valid hop in X-Forwarded-For (anti-spoof)."""
    if not xff:
        return None
    hops = [ip for part in xff.split(",") if (ip := _valid_ip(part)) is not None]
    if not hops:
        return None
    for hop in reversed(hops):
        if not _is_trusted_proxy(hop, networks):
            return hop
    return hops[0]


def client_ip(
    request: Request,
    *,
    trusted_networks: Optional[tuple[IPNetwork, ...]] = None,
    prefer_xff: Optional[bool] = None,
) -> str:
    """Resolve the real client IP only when the immediate TCP peer is a trusted proxy."""
    nets = _TRUSTED_PROXY_NETWORKS if trusted_networks is None else trusted_networks
    peer = get_remote_address(request)
    if not _is_trusted_proxy(peer, nets):
        return peer

    use_xff_first = _PREFER_XFF if prefer_xff is None else prefer_xff
    cf_ip = _valid_ip(request.headers.get("CF-Connecting-IP"))
    xff_ip = _extract_xff_client(request.headers.get("X-Forwarded-For"), nets)
    ordered = (xff_ip, cf_ip) if use_xff_first else (cf_ip, xff_ip)
    for candidate in ordered:
        if candidate:
            return candidate
    return peer


limiter = Limiter(
    key_func=client_ip,
    storage_uri=REDIS_URL,
    strategy="fixed-window",
    enabled=_LIMITER_ENABLED,
)
