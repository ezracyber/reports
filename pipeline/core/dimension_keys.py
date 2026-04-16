"""
pipeline/core/dimension_keys.py — Canonical dimension key registry.

All JSONB dimension keys written to the datapoint table must come from this
registry. Prevents "Region" vs "region" vs "REGION" drift across pipeline runs.

Usage:
    from pipeline.core.dimension_keys import canonicalise_key, validate_dimensions

    dims = {"Region": "Dar es Salaam", "Operator": "Vodacom", "Technology": "4G"}
    clean = {canonicalise_key(k): v.strip().lower() for k, v in dims.items()}
    # → {"region": "dar es salaam", "operator": "vodacom", "technology": "4g"}

    validate_dimensions(clean)  # raises ValueError if unknown key
"""

from __future__ import annotations

import logging
from typing import Any

from pipeline.core.region_detector import normalise_region_name

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Allowed keys — all lowercase
# ---------------------------------------------------------------------------

ALLOWED_KEYS: frozenset[str] = frozenset({
    # Geographic
    "region",
    "district",
    "ward",
    "zone",
    "country",

    # Operator / provider
    "operator",
    "provider",
    "licensee",
    "isp",

    # Technology / service type
    "technology",           # 2G, 3G, 4G, 5G, FTTH, etc.
    "service_type",         # voice, data, sms, broadband
    "spectrum_band",        # 700MHz, 1800MHz, etc.
    "network_type",         # mobile, fixed, satellite

    # Subscriber segments
    "subscriber_type",      # prepaid, postpaid, corporate, individual
    "customer_segment",

    # Time / period
    "year",
    "quarter",
    "month",
    "period",

    # Regulation / licence
    "licence_type",
    "licence_category",
    "service_category",

    # Infrastructure
    "site_type",            # tower, indoor, outdoor
    "coverage_type",        # urban, rural, peri-urban

    # Generic catch-all for tables that don't fit above
    "category",
    "subcategory",
    "type",
    "segment",
})


# ---------------------------------------------------------------------------
# Alias map — common alternate names → canonical key
# ---------------------------------------------------------------------------

_ALIASES: dict[str, str] = {
    # Region variants
    "regions":          "region",
    "mkoa":             "region",       # Swahili
    "mikoa":            "region",       # Swahili plural
    "wilaya":           "district",     # Swahili
    "area":             "region",

    # Operator variants
    "operators":        "operator",
    "telecom":          "operator",
    "network_operator": "operator",
    "mnos":             "operator",
    "mno":              "operator",
    "isp_name":         "isp",

    # Technology variants
    "tech":             "technology",
    "technologies":     "technology",
    "teknolojia":       "technology",   # Swahili
    "generation":       "technology",
    "standard":         "technology",
    "access_type":      "technology",

    # Service variants
    "service":          "service_type",
    "services":         "service_type",
    "huduma":           "service_type", # Swahili

    # Subscriber variants
    "subscriber":       "subscriber_type",
    "subscribers":      "subscriber_type",
    "customer":         "customer_segment",
    "customers":        "customer_segment",

    # Time variants
    "yr":               "year",
    "qtr":              "quarter",
    "q":                "quarter",
    "month_name":       "month",

    # Licence variants
    "licence":          "licence_type",
    "license":          "licence_type",
    "license_type":     "licence_type",
}

# Keys that receive Title Case normalisation (operator names, provider names).
# Defined as a set so callers can check membership without re-typing the list.
OPERATOR_LIKE_KEYS: frozenset[str] = frozenset({"operator", "provider", "licensee", "isp"})


# ---------------------------------------------------------------------------
# Core functions
# ---------------------------------------------------------------------------

def canonicalise_key(raw_key: str) -> str:
    """Return the canonical lowercase dimension key for a raw column header.

    Steps:
    1. Strip and lowercase.
    2. Replace spaces/hyphens/slashes with underscores.
    3. Check alias map (exact match only — no fuzzy/substring matching).
    4. Check ALLOWED_KEYS directly.
    5. If not found, return the cleaned key as-is (caller may validate later).

    Does NOT raise — use validate_dimensions() for strict validation.
    Does NOT use fuzzy/substring matching to avoid false positives
    (e.g. a raw header "network_type" should stay "network_type", not
    be swallowed by the "network" → "operator" alias).
    """
    cleaned = (
        raw_key
        .strip()
        .lower()
        .replace(" ", "_")
        .replace("-", "_")
        .replace("/", "_")
        .replace("(", "")
        .replace(")", "")
        .strip("_")
    )

    if cleaned in _ALIASES:
        return _ALIASES[cleaned]

    if cleaned in ALLOWED_KEYS:
        return cleaned

    # No match found — return cleaned key as-is.
    # build_dimensions() will filter it out; validate_dimensions() will warn.
    return cleaned


def canonicalise_value(key: str, value: str) -> str:
    """Return a normalised dimension value for a given key.

    Values are always:
    - Stripped of whitespace
    - Lowercased
    - Technology values normalised (e.g. "4g" not "4G" or "LTE")

    Special handling per key:
        region     → Title case (e.g. "dar es salaam" → "Dar es Salaam")
                     via region_detector.normalise_region_name
        technology → uppercase abbreviations (4G, 3G, 5G, 2G, LTE, FTTH)
        operator   → Title case
    """
    v = value.strip()

    if key == "region":
        return normalise_region_name(v)

    if key == "technology":
        return _normalise_technology(v)

    if key in OPERATOR_LIKE_KEYS:
        return v.title()

    return v.lower()


# Pre-built at module level — avoids per-call dict allocation in hot path.
_TECHNOLOGY_ALIASES: dict[str, str] = {
    "2G": "2G",
    "GSM": "2G",
    "3G": "3G",
    "WCDMA": "3G",
    "UMTS": "3G",
    "HSPA": "3G",
    "HSPA+": "3G",
    "4G": "4G",
    "LTE": "4G",
    "LTE-A": "4G",
    "5G": "5G",
    "NR": "5G",
    "FTTH": "FTTH",
    "FTTB": "FTTB",
    "FTTX": "FTTx",
    "WIMAX": "WiMAX",
    "WIFI": "WiFi",
    "WI-FI": "WiFi",
    "SATELLITE": "Satellite",
    "VSAT": "VSAT",
}


def _normalise_technology(value: str) -> str:
    """Normalise technology/generation strings to canonical short form."""
    v = value.strip().upper()
    return _TECHNOLOGY_ALIASES.get(v, value.strip())


def validate_dimensions(dimensions: dict[str, Any], strict: bool = False) -> list[str]:
    """Validate a dimensions dict against ALLOWED_KEYS.

    Args:
        dimensions: Dict of {key: value} pairs.
        strict: If True, raises ValueError on unknown keys.
                If False, returns a list of unknown key warnings.

    Returns:
        List of warning strings for unknown keys (empty if all valid).

    Raises:
        ValueError: If strict=True and unknown keys are found.
    """
    warnings: list[str] = []
    for key in dimensions:
        if key not in ALLOWED_KEYS:
            msg = f"Unknown dimension key: {key!r} (not in ALLOWED_KEYS)"
            if strict:
                raise ValueError(msg)
            warnings.append(msg)
    return warnings


def build_dimensions(raw: dict[str, str]) -> dict[str, str]:
    """Build a clean dimensions dict from raw {header: cell_value} pairs.

    Canonicalises keys and values. Skips empty values. Keys that do not
    resolve to a known ALLOWED_KEY are logged at DEBUG level and dropped —
    check logs when developing against new PDF layouts to discover headers
    that should be added to ALLOWED_KEYS or _ALIASES.

    Returns a clean dict ready for insertion into datapoint.dimensions.
    """
    result: dict[str, str] = {}
    for raw_key, raw_value in raw.items():
        if not raw_value or not raw_value.strip():
            continue
        key = canonicalise_key(raw_key)
        if key not in ALLOWED_KEYS:
            # Not a recognised dimension — skip it (don't pollute JSONB).
            # Log at DEBUG so pipeline operators can discover new headers.
            logger.debug(
                "build_dimensions: dropping unrecognised key %r (raw: %r) — "
                "add to ALLOWED_KEYS or _ALIASES if this is a real dimension",
                key, raw_key,
            )
            continue
        value = canonicalise_value(key, raw_value)
        if value:
            result[key] = value
    return result
