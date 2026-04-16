"""
pipeline/core/text_utils.py — Text parsing helpers for pdftotext -layout output.

pdftotext -layout preserves column positions using spaces. Columns have ±2-char
positional drift between rows (word wrap, font kerning differences). All parsing
here is tolerant of that drift.

Key concepts:
    - A "block" is a contiguous group of non-empty lines (one table candidate).
    - Column boundaries are detected from the header row's word positions.
    - Data rows are split using those boundaries with DRIFT tolerance.
    - Numeric cleaning handles: commas, spaces, dashes, parentheses for negatives.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterator, Optional

# How many characters of positional drift to tolerate when splitting columns.
COLUMN_DRIFT = 3


# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------

@dataclass
class TextBlock:
    """A contiguous group of non-empty lines from pdftotext output."""
    lines: list[str] = field(default_factory=list)
    start_line: int = 0   # line number in original text (for debugging)

    @property
    def header(self) -> str:
        """First non-empty line — usually the table header row."""
        for line in self.lines:
            if line.strip():
                return line
        return ""

    @property
    def data_lines(self) -> list[str]:
        """All lines after the header."""
        found_header = False
        result = []
        for line in self.lines:
            if not found_header:
                if line.strip():
                    found_header = True
                continue
            result.append(line)
        return result

    def __len__(self) -> int:
        return len(self.lines)


@dataclass
class ColumnBoundary:
    """A detected column with its start/end character positions."""
    start: int
    end: int    # exclusive; -1 means "to end of line"
    header_text: str = ""

    def extract(self, line: str) -> str:
        """Extract text at this column position from a line, tolerant of drift."""
        s = max(0, self.start - COLUMN_DRIFT)
        e = (len(line) if self.end == -1
             else min(len(line), self.end + COLUMN_DRIFT))
        return line[s:e].strip()


# ---------------------------------------------------------------------------
# Block extraction
# ---------------------------------------------------------------------------

def extract_blocks(text: str, min_lines: int = 2) -> list[TextBlock]:
    """Split pdftotext output into TextBlocks separated by blank lines.

    Args:
        text: Full pdftotext -layout output.
        min_lines: Minimum non-empty lines for a block to be kept.

    Returns:
        List of TextBlock objects, in document order.
    """
    blocks: list[TextBlock] = []
    current_lines: list[str] = []
    current_start = 0

    for i, raw_line in enumerate(text.splitlines()):
        # Strip trailing whitespace but preserve leading (column alignment)
        line = raw_line.rstrip()

        if line.strip():
            if not current_lines:
                current_start = i
            current_lines.append(line)
        else:
            if len([l for l in current_lines if l.strip()]) >= min_lines:
                blocks.append(TextBlock(lines=current_lines[:], start_line=current_start))
            current_lines = []

    # Final block
    if len([l for l in current_lines if l.strip()]) >= min_lines:
        blocks.append(TextBlock(lines=current_lines[:], start_line=current_start))

    return blocks


def iter_pages(text: str) -> Iterator[tuple[int, str]]:
    """Split pdftotext output into pages by form-feed character.

    Yields (page_number, page_text) tuples, 1-indexed.
    """
    pages = text.split("\f")
    for i, page in enumerate(pages, start=1):
        if page.strip():
            yield i, page


# ---------------------------------------------------------------------------
# Column boundary detection
# ---------------------------------------------------------------------------

def detect_columns(header_line: str) -> list[ColumnBoundary]:
    """Detect column boundaries from a header line.

    Finds sequences of non-whitespace words and treats each run of whitespace
    (2+ spaces) as a column separator. Single spaces within a header word are
    preserved (e.g. "Dar es Salaam").

    Returns a list of ColumnBoundary objects covering the full line width.
    """
    # Split on 2+ consecutive spaces to find column groups.
    # Single spaces within a column header (e.g. "Dar es Salaam") are preserved.
    col_groups: list[tuple[int, int, str]] = []
    for m in re.finditer(r'\S.*?(?=\s{2,}|$)', header_line):
        col_groups.append((m.start(), m.end(), m.group().strip()))

    if not col_groups:
        return []

    boundaries: list[ColumnBoundary] = []
    for i, (start, end, text) in enumerate(col_groups):
        if i + 1 < len(col_groups):
            next_start = col_groups[i + 1][0]
            boundaries.append(ColumnBoundary(start=start, end=next_start, header_text=text))
        else:
            boundaries.append(ColumnBoundary(start=start, end=-1, header_text=text))

    return boundaries


# ---------------------------------------------------------------------------
# Row splitting
# ---------------------------------------------------------------------------

def split_row(line: str, columns: list[ColumnBoundary]) -> list[str]:
    """Split a data row into cell values using column boundaries.

    Applies COLUMN_DRIFT tolerance on each boundary.

    Returns a list of strings, one per column. Empty string for missing cells.
    """
    return [col.extract(line) for col in columns]


def parse_table_rows(
    block: TextBlock,
    columns: list[ColumnBoundary],
    skip_empty: bool = True,
) -> list[list[str]]:
    """Parse all data rows of a block into a list of cell-value lists.

    Args:
        block: TextBlock to parse.
        columns: Column boundaries detected from the header.
        skip_empty: If True, skip rows where all cells are empty.

    Returns:
        List of rows, each row is a list of cell strings.
    """
    rows = []
    for line in block.data_lines:
        if not line.strip():
            continue
        cells = split_row(line, columns)
        if skip_empty and all(c == "" for c in cells):
            continue
        rows.append(cells)
    return rows


# ---------------------------------------------------------------------------
# Value cleaning
# ---------------------------------------------------------------------------

_NUMERIC_RE = re.compile(
    r'^'
    r'(?P<neg1>-\s*)?'          # leading minus (possibly with space)
    r'(?P<open>\()?'             # opening paren for negative
    r'[\s]*'
    r'(?P<digits>[\d,\s]+)'      # digits with commas/spaces
    r'(?P<frac>\.\d+)?'          # optional decimal part
    r'[\s]*'
    r'(?P<close>\))?'            # closing paren
    r'(?P<unit>[%KMBkm])?'       # optional unit suffix
    r'$'
)


def clean_numeric(value: str) -> Optional[float]:
    """Parse a cell value as a float. Returns None if not numeric.

    Handles:
        "1,234,567"   → 1234567.0
        "45.3"        → 45.3
        "(1,200)"     → -1200.0   (accounting negatives)
        "-  500"      → -500.0
        "12K"         → 12000.0
        "3.5M"        → 3500000.0
        "75%"         → 75.0
        "N/A", "-", "" → None
    """
    if not value:
        return None

    v = value.strip()

    # Common non-numeric sentinels
    if v in ("-", "—", "N/A", "n/a", "NA", "*", "...", "nil", "Nil", "NIL"):
        return None

    m = _NUMERIC_RE.match(v)
    if not m:
        return None

    digits_str = m.group("digits").replace(",", "").replace(" ", "")
    frac_str = m.group("frac") or ""

    try:
        number = float(digits_str + frac_str)
    except ValueError:
        return None

    # Parentheses or leading minus = negative
    if m.group("open") or m.group("neg1"):
        number = -number

    # Unit multipliers
    unit = m.group("unit")
    if unit in ("K", "k"):
        number *= 1_000
    elif unit in ("M",):
        number *= 1_000_000
    elif unit in ("B",):
        number *= 1_000_000_000

    return number


def clean_text(value: str) -> str:
    """Normalize a text cell value.

    - Strips leading/trailing whitespace
    - Collapses internal multiple spaces to single space
    - Removes non-printable characters
    """
    v = value.strip()
    v = re.sub(r'[^\x20-\x7E\u00A0-\uFFFF]', '', v)   # drop non-printable
    v = re.sub(r' {2,}', ' ', v)                        # collapse spaces
    return v


def is_likely_header(line: str) -> bool:
    """Heuristic: does this line look like a table header?

    A header usually has mostly alphabetic content, few or no numbers,
    and multiple words separated by large whitespace gaps.
    """
    stripped = line.strip()
    if not stripped:
        return False

    # Count alpha vs numeric chars
    alpha = sum(1 for c in stripped if c.isalpha())
    digit = sum(1 for c in stripped if c.isdigit())

    if alpha == 0:
        return False

    # If more than 60% digits, likely a data row
    total = alpha + digit
    if total > 0 and digit / total > 0.6:
        return False

    # Must have at least 2 whitespace-separated tokens
    tokens = stripped.split()
    return len(tokens) >= 2


def is_separator_line(line: str) -> bool:
    """Detect horizontal rule / separator lines (dashes, equals, underscores)."""
    stripped = line.strip()
    if not stripped:
        return False
    non_sep = re.sub(r'[-=_\s|+]', '', stripped)
    return len(non_sep) == 0 and len(stripped) >= 3


def find_table_title(lines_before_header: list[str], max_search: int = 5) -> Optional[str]:
    """Look backwards from a table header to find a title line.

    Typically the title is 1-3 lines above the header, is short, and contains
    mostly alphabetic content (no numbers).

    Returns the best candidate title, or None.
    """
    candidates = []
    for line in reversed(lines_before_header[-max_search:]):
        stripped = line.strip()
        if not stripped:
            continue
        if is_separator_line(stripped):
            continue
        # Title lines tend to be short and mostly alpha
        if len(stripped) < 200 and sum(c.isalpha() for c in stripped) > len(stripped) * 0.4:
            candidates.append(stripped)
            break   # take the closest non-empty, non-separator line

    return candidates[0] if candidates else None
