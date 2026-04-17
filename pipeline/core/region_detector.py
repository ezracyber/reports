"""
pipeline/core/region_detector.py — Tanzania region detection for table headers.

TANZANIA_REGIONS contains all 31 administrative regions as of 2024.
Used to identify tables with regional breakdowns (rows or columns represent regions).

Detection strategy:
    1. Header scan: check if a header row contains 3+ region names
       (suggesting columns are regions).
    2. Column scan: check if the first/label column contains region names
       (suggesting rows are regions).
    3. Return a RegionMatch result with match type, matched names, and confidence.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


# ---------------------------------------------------------------------------
# Region list — 31 Tanzania administrative regions (2024)
# ---------------------------------------------------------------------------

TANZANIA_REGIONS: list[str] = [
    "Arusha",
    "Dar es Salaam",
    "Dodoma",
    "Geita",
    "Iringa",
    "Kagera",
    "Katavi",
    "Kigoma",
    "Kilimanjaro",
    "Lindi",
    "Manyara",
    "Mara",
    "Mbeya",
    "Mjini Magharibi",       # Zanzibar Urban/West
    "Morogoro",
    "Mtwara",
    "Mwanza",
    "Njombe",
    "Pemba Kaskazini",       # North Pemba
    "Pemba Kusini",          # South Pemba
    "Pwani",                 # Coast
    "Rukwa",
    "Ruvuma",
    "Shinyanga",
    "Simiyu",
    "Singida",
    "Songwe",
    "Tabora",
    "Tanga",
    "Kaskazini Unguja",      # North Zanzibar
    "Kusini Unguja",         # South Zanzibar
]

# Guard: use explicit raise (not assert) so -O flag doesn't suppress it.
if len(TANZANIA_REGIONS) != 31:
    raise ValueError(
        f"TANZANIA_REGIONS must contain exactly 31 regions, got {len(TANZANIA_REGIONS)}. "
        "Update the list in pipeline/core/region_detector.py."
    )

# Pre-build lowercase → canonical lookup for fast matching.
# dict[lower_name, canonical_name] is O(1) vs the previous O(n) linear scan.
_REGIONS_LOWER: dict[str, str] = {r.lower(): r for r in TANZANIA_REGIONS}

# Build a regex that matches any region name (case-insensitive, word boundaries)
_REGION_PATTERN = re.compile(
    r'\b(' + '|'.join(re.escape(r) for r in sorted(TANZANIA_REGIONS, key=len, reverse=True)) + r')\b',
    re.IGNORECASE,
)

# Minimum regions found to classify a header/column as "regional breakdown"
MIN_REGIONS_FOR_MATCH = 3

# Common abbreviations and alternate spellings found in TCRA PDFs.
# Defined at module level (not per-call) to avoid re-allocation on every invocation.
_REGION_ALIASES: dict[str, str] = {
    "dsm":           "Dar es Salaam",
    "dar":           "Dar es Salaam",
    "dar es salaam": "Dar es Salaam",
    "coast":         "Pwani",
    "mji mkuu":      "Dodoma",
    "mwanza city":   "Mwanza",
    "arusha city":   "Arusha",
}


# ---------------------------------------------------------------------------
# Result types
# ---------------------------------------------------------------------------

class RegionMatchType(str, Enum):
    header_columns = "header_columns"   # regions appear as column headers
    label_column   = "label_column"     # regions appear in the first column (rows)
    none           = "none"


@dataclass
class RegionMatch:
    match_type: RegionMatchType = RegionMatchType.none
    matched_regions: list[str] = field(default_factory=list)
    confidence: float = 0.0   # 0–1

    @property
    def is_regional(self) -> bool:
        return self.match_type != RegionMatchType.none


# ---------------------------------------------------------------------------
# Core detection functions
# ---------------------------------------------------------------------------

def find_regions_in_text(text: str) -> list[str]:
    """Return a list of Tanzania region names found in text (case-insensitive).

    Returns region names in their canonical casing from TANZANIA_REGIONS.
    Duplicates removed, order preserved by first occurrence.
    """
    seen: set[str] = set()
    found: list[str] = []
    for m in _REGION_PATTERN.finditer(text):
        canonical = _canonical_region(m.group())
        if canonical and canonical not in seen:
            seen.add(canonical)
            found.append(canonical)
    return found


def _canonical_region(name: str) -> Optional[str]:
    """Return the canonical casing for a matched region name, or None.

    Uses the pre-built _REGIONS_LOWER dict for O(1) lookup instead of
    a linear scan over TANZANIA_REGIONS.
    """
    return _REGIONS_LOWER.get(name.lower().strip())


def detect_regional_table(
    header_line: str,
    data_rows: list[list[str]],
    min_matches: int = MIN_REGIONS_FOR_MATCH,
) -> RegionMatch:
    """Determine if a table has a regional breakdown.

    Checks two patterns:
    1. Regions as column headers (header_columns): the header row contains
       several region names as individual column headers.
    2. Regions as row labels (label_column): the first cell of each data row
       contains a region name.

    Args:
        header_line: Raw header line string from the table.
        data_rows: Parsed data rows (list of cell lists).
        min_matches: Minimum region matches required to classify as regional.

    Returns:
        RegionMatch with type, matched names, and confidence.
    """
    # --- Pattern 1: regions as column headers ---
    header_regions = find_regions_in_text(header_line)
    if len(header_regions) >= min_matches:
        # Scale: >= 1/5 of all regions in the header → full confidence.
        # Multiplier of 5 calibrated against TCRA quarterly statistics tables.
        confidence = min(1.0, len(header_regions) / len(TANZANIA_REGIONS) * 5)
        return RegionMatch(
            match_type=RegionMatchType.header_columns,
            matched_regions=header_regions,
            confidence=confidence,
        )

    # --- Pattern 2: regions as row labels (first column) ---
    if data_rows:
        # Single pass: collect per-row matches and build deduped list simultaneously.
        row_matches: list[list[str]] = [
            find_regions_in_text(row[0]) if row else []
            for row in data_rows
        ]

        seen: set[str] = set()
        unique_label_regions: list[str] = []
        for matches in row_matches:
            for r in matches:
                if r not in seen:
                    seen.add(r)
                    unique_label_regions.append(r)

        if len(unique_label_regions) >= min_matches:
            # Coverage: what fraction of rows have a recognised region label?
            rows_with_region = sum(1 for m in row_matches if m)
            confidence = rows_with_region / len(data_rows) if data_rows else 0.0
            return RegionMatch(
                match_type=RegionMatchType.label_column,
                matched_regions=unique_label_regions,
                confidence=confidence,
            )

    return RegionMatch()


def is_national_total_row(cell: str) -> bool:
    """Heuristic: does this label cell represent a national total row?

    Examples: "Total", "Tanzania", "National", "Grand Total", "All Regions"
    """
    lower = cell.strip().lower()
    keywords = {"total", "tanzania", "national", "grand total", "all regions",
                "mainland", "zanzibar", "subtotal", "sub-total"}
    return lower in keywords or any(k in lower for k in keywords)


def normalise_region_name(name: str) -> str:
    """Return the canonical region name for a given string, or the original.

    Handles common abbreviations and alternate spellings found in TCRA PDFs:
        "DSM" → "Dar es Salaam"
        "Dar" → "Dar es Salaam"
        "Mji Mkuu" → "Dodoma"   (capital city reference sometimes used)
        "Coast" → "Pwani"
    """
    lower = name.strip().lower()
    if lower in _REGION_ALIASES:
        return _REGION_ALIASES[lower]

    canonical = _canonical_region(name)
    return canonical if canonical else name
