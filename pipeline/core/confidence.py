"""
pipeline/core/confidence.py — Confidence scoring for extracted tables.

Thresholds (from design doc):
    Pipeline A (post-2020, Word-generated, selectable text):
        block   < 65
        review  65–79
        publish >= 80

    Pipeline B (pre-2020, Excel-printed):
        block   < 45
        review  45–64
        publish >= 65

A score is built from multiple signals. Each signal contributes a weight.
Final score is 0–100. Verdict is assigned by threshold lookup.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from pipeline.models import ConfidenceVerdict, PipelineType
from pipeline.core.text_utils import clean_numeric


# ---------------------------------------------------------------------------
# Thresholds
# ---------------------------------------------------------------------------

THRESHOLDS: dict[PipelineType, dict[str, int]] = {
    PipelineType.A: {"publish": 80, "review": 65},
    PipelineType.B: {"publish": 65, "review": 45},
}


def score_to_verdict(score: float, pipeline: PipelineType) -> ConfidenceVerdict:
    """Convert a 0–100 confidence score to a ConfidenceVerdict."""
    t = THRESHOLDS[pipeline]
    if score >= t["publish"]:
        return ConfidenceVerdict.publish
    if score >= t["review"]:
        return ConfidenceVerdict.review
    return ConfidenceVerdict.block


# ---------------------------------------------------------------------------
# Score signals
# ---------------------------------------------------------------------------

@dataclass
class ScoreSignals:
    """Individual scoring signals for a table extraction.

    Each signal is a float 0.0–1.0. They are combined into a final 0–100 score
    via weighted average.
    """

    # What fraction of data cells contain a parseable numeric value (0–1).
    # A well-structured stats table should be mostly numeric.
    numeric_density: float = 0.0

    # What fraction of rows have the expected column count (0–1).
    # If columns were detected but many rows don't align: bad sign.
    column_alignment: float = 0.0

    # Was a meaningful table title found? (0 or 1)
    has_title: float = 0.0

    # Was a header row detected that matches known TCRA patterns? (0–1)
    header_quality: float = 0.0

    # Row count signal: very short tables (< 2 data rows) score lower.
    # 0.0 for 0 rows, 0.5 for 1 row, 1.0 for 2+ rows.
    row_count_signal: float = 0.0

    # Did the extraction find at least one recognised dimension key
    # (region, operator, technology, etc.)? (0 or 1)
    dimension_found: float = 0.0

    # Penalty for excessive non-printable / garbage characters in cells (0–1).
    # 1.0 = clean text, 0.0 = mostly garbage.
    text_cleanliness: float = 1.0

    # Optional: was the table found on a page that looks like a stats page?
    # (0 or 1, based on page-level heuristics from the caller)
    stats_page_signal: float = 0.0

    # Extra freeform adjustments (positive or negative, clamped to [-30, +30])
    # Used for things like: "this table was explicitly labelled 'Table X'" (+10)
    # or "raw text extraction produced mostly garbage" (-25).
    adjustments: list[tuple[str, float]] = field(default_factory=list)


# Weights for each signal (must sum to 1.0)
_WEIGHTS: dict[str, float] = {
    "numeric_density":   0.25,
    "column_alignment":  0.20,
    "has_title":         0.10,
    "header_quality":    0.10,
    "row_count_signal":  0.10,
    "dimension_found":   0.10,
    "text_cleanliness":  0.10,
    "stats_page_signal": 0.05,
}

# Guard: weights must sum to exactly 1.0 — use explicit raise, not assert,
# so this is caught even when Python is run with -O (optimise flag).
if abs(sum(_WEIGHTS.values()) - 1.0) >= 1e-9:
    raise ValueError(
        f"_WEIGHTS must sum to 1.0, got {sum(_WEIGHTS.values()):.10f}. "
        "Fix the weights dict in pipeline/core/confidence.py."
    )


def compute_score(signals: ScoreSignals) -> float:
    """Compute a 0–100 confidence score from ScoreSignals.

    Weighted average of all signals, then adjustments applied, clamped to [0, 100].
    """
    weighted = (
        signals.numeric_density   * _WEIGHTS["numeric_density"]
        + signals.column_alignment  * _WEIGHTS["column_alignment"]
        + signals.has_title         * _WEIGHTS["has_title"]
        + signals.header_quality    * _WEIGHTS["header_quality"]
        + signals.row_count_signal  * _WEIGHTS["row_count_signal"]
        + signals.dimension_found   * _WEIGHTS["dimension_found"]
        + signals.text_cleanliness  * _WEIGHTS["text_cleanliness"]
        + signals.stats_page_signal * _WEIGHTS["stats_page_signal"]
    ) * 100.0

    # Apply adjustments (each is a (reason, delta) tuple)
    total_adj = sum(delta for _, delta in signals.adjustments)
    total_adj = max(-30.0, min(30.0, total_adj))   # clamp

    return max(0.0, min(100.0, weighted + total_adj))


# ---------------------------------------------------------------------------
# High-level builder
# ---------------------------------------------------------------------------

@dataclass
class TableScorer:
    """Build a ScoreSignals from extracted table data and compute score + verdict."""

    pipeline_type: PipelineType
    rows: list[list[str]]           # parsed data rows (list of cell-value lists)
    n_columns: int                  # expected column count from header detection
    title: Optional[str] = None     # extracted title (or None)
    header_line: str = ""           # raw header line
    dimension_keys_found: list[str] = field(default_factory=list)
    is_stats_page: bool = False

    def score(self) -> tuple[float, ConfidenceVerdict, ScoreSignals]:
        """Returns (score_0_100, verdict, signals)."""
        signals = ScoreSignals()

        # --- numeric_density ---
        if self.rows:
            total_cells = 0
            numeric_cells = 0
            for row in self.rows:
                for cell in row:
                    if cell.strip():
                        total_cells += 1
                        if clean_numeric(cell) is not None:
                            numeric_cells += 1
            if total_cells > 0:
                # Don't penalise dimension columns (region, operator, etc. — text values).
                # Use actual dimension column count from the caller, not a fixed 1.
                # Assumption: each dimension column contributes ~1 non-numeric cell per row.
                n_dim_cols = max(1, len(self.dimension_keys_found))
                label_cells = len(self.rows) * n_dim_cols
                value_cells = max(0, total_cells - label_cells)
                numeric_in_value_cols = max(0, numeric_cells - label_cells)
                if value_cells > 0:
                    signals.numeric_density = numeric_in_value_cols / value_cells
                else:
                    signals.numeric_density = 0.5   # can't tell — no value columns detected

        # --- column_alignment ---
        if self.rows and self.n_columns > 0:
            aligned = sum(1 for row in self.rows if len(row) == self.n_columns)
            signals.column_alignment = aligned / len(self.rows)

        # --- has_title ---
        signals.has_title = 1.0 if (self.title and len(self.title.strip()) >= 5) else 0.0

        # --- header_quality ---
        if self.header_line.strip():
            alpha = sum(c.isalpha() for c in self.header_line)
            total = len(self.header_line.replace(" ", ""))
            if total > 0:
                signals.header_quality = min(1.0, alpha / total)

        # --- row_count_signal ---
        n = len(self.rows)
        if n == 0:
            signals.row_count_signal = 0.0
        elif n == 1:
            signals.row_count_signal = 0.5
        elif n < 5:
            signals.row_count_signal = 0.8
        else:
            signals.row_count_signal = 1.0

        # --- dimension_found ---
        signals.dimension_found = 1.0 if self.dimension_keys_found else 0.0

        # --- text_cleanliness ---
        all_text = " ".join(cell for row in self.rows for cell in row)
        if all_text:
            printable = sum(1 for c in all_text if 0x20 <= ord(c) <= 0x7E or ord(c) > 0xA0)
            signals.text_cleanliness = printable / len(all_text)

        # --- stats_page_signal ---
        signals.stats_page_signal = 1.0 if self.is_stats_page else 0.0

        # --- adjustments ---
        # If fewer than 2 columns detected, penalise heavily
        if self.n_columns < 2:
            signals.adjustments.append(("too_few_columns", -20.0))

        # If all rows have identical length as header and no numeric content: probably not a table
        if signals.numeric_density < 0.05 and len(self.rows) > 1:
            signals.adjustments.append(("no_numeric_content", -15.0))

        final_score = compute_score(signals)
        verdict = score_to_verdict(final_score, self.pipeline_type)
        return final_score, verdict, signals


# ---------------------------------------------------------------------------
# Row-level confidence
# ---------------------------------------------------------------------------

def row_confidence(cells: list[str], n_expected: int) -> float:
    """Quick row-level confidence (0–100).

    Checks:
    - Column count matches expectation
    - At least one non-empty cell
    - At least one parseable numeric (for data rows)
    """
    if not cells or all(c.strip() == "" for c in cells):
        return 0.0

    score = 50.0

    # Column count
    if len(cells) == n_expected:
        score += 20.0
    elif abs(len(cells) - n_expected) <= 1:
        score += 10.0
    else:
        score -= 15.0

    # Numeric presence
    has_numeric = any(clean_numeric(c) is not None for c in cells[1:])  # skip label col
    if has_numeric:
        score += 30.0
    else:
        score -= 10.0

    return max(0.0, min(100.0, score))
