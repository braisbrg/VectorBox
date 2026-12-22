"""Supported country-code validation for streaming-provider lookups."""

VALID_COUNTRY_CODES: frozenset[str] = frozenset({
    "AR", "AT", "AU", "BE", "BR", "CA", "CH", "CL", "CN", "CO",
    "CZ", "DE", "DK", "EG", "ES", "FI", "FR", "GB", "GR", "HK",
    "ID", "IE", "IL", "IN", "IT", "JP", "KR", "MX", "MY", "NL",
    "NO", "NZ", "PE", "PH", "PL", "PT", "RU", "SE", "SG", "TH",
    "TR", "TW", "US", "UY", "VN", "ZA",
})


def normalize_country_code(
    code: str | None,
    default: str = "ES",
    *,
    strict: bool = False,
) -> str:
    """Normalize a 2-letter country code against `VALID_COUNTRY_CODES`."""
    cleaned = (code or "").strip().upper()
    if len(cleaned) == 2 and cleaned.isascii() and cleaned.isalpha() and cleaned in VALID_COUNTRY_CODES:
        return cleaned
    if strict:
        raise ValueError(f"Unsupported country code: {code!r}")
    return default
