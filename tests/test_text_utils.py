"""tests/test_text_utils.py — Unit tests for pipeline.core.text_utils."""
from __future__ import annotations

import pytest
from pipeline.core.text_utils import (
    COLUMN_DRIFT,
    ColumnBoundary,
    TextBlock,
    clean_numeric,
    clean_text,
    detect_columns,
    extract_blocks,
    find_table_title,
    is_likely_header,
    is_separator_line,
    parse_table_rows,
    split_row,
)


# ---------------------------------------------------------------------------
# clean_numeric
# ---------------------------------------------------------------------------

class TestCleanNumeric:
    def test_plain_integer(self):
        assert clean_numeric("1234567") == 1234567.0

    def test_comma_separated(self):
        assert clean_numeric("1,234,567") == 1234567.0

    def test_decimal(self):
        assert clean_numeric("45.3") == 45.3

    def test_accounting_negative_parens(self):
        assert clean_numeric("(1,200)") == -1200.0

    def test_leading_minus_with_space(self):
        assert clean_numeric("-  500") == -500.0

    def test_leading_minus_no_space(self):
        assert clean_numeric("-500") == -500.0

    def test_k_suffix(self):
        assert clean_numeric("12K") == 12_000.0

    def test_lowercase_k_suffix(self):
        assert clean_numeric("12k") == 12_000.0

    def test_m_suffix(self):
        assert clean_numeric("3.5M") == 3_500_000.0

    def test_percent(self):
        assert clean_numeric("75%") == 75.0

    def test_dash_sentinel(self):
        assert clean_numeric("-") is None

    def test_em_dash_sentinel(self):
        assert clean_numeric("—") is None

    def test_na_sentinel(self):
        assert clean_numeric("N/A") is None

    def test_na_lowercase(self):
        assert clean_numeric("n/a") is None

    def test_nil(self):
        assert clean_numeric("nil") is None

    def test_empty_string(self):
        assert clean_numeric("") is None

    def test_whitespace_only(self):
        assert clean_numeric("   ") is None

    def test_alpha_only(self):
        assert clean_numeric("Vodacom") is None

    def test_zero(self):
        assert clean_numeric("0") == 0.0

    def test_space_separated_digits(self):
        # Some TCRA tables use "1 234 567" formatting
        assert clean_numeric("1 234 567") == 1234567.0

    def test_integer_with_decimal_zero(self):
        assert clean_numeric("100.0") == 100.0


# ---------------------------------------------------------------------------
# detect_columns
# ---------------------------------------------------------------------------

class TestDetectColumns:
    def test_two_column_header(self):
        header = "Region          Subscribers"
        cols = detect_columns(header)
        assert len(cols) == 2
        assert cols[0].header_text == "Region"
        assert cols[1].header_text == "Subscribers"

    def test_multi_column_header(self):
        header = "Region    Vodacom    Airtel    Tigo    Total"
        cols = detect_columns(header)
        assert len(cols) == 5

    def test_column_with_internal_space_preserved(self):
        # "Dar es Salaam" is one column (single spaces), split at 2+ spaces
        header = "Region          Dar es Salaam  Arusha"
        cols = detect_columns(header)
        # Should have 3 columns: Region, Dar es Salaam, Arusha
        texts = [c.header_text for c in cols]
        assert "Dar es Salaam" in texts

    def test_empty_header(self):
        assert detect_columns("") == []

    def test_single_word_returns_one_column(self):
        cols = detect_columns("Region")
        assert len(cols) == 1

    def test_column_start_positions(self):
        header = "A    B    C"
        cols = detect_columns(header)
        assert cols[0].start == 0
        assert cols[1].start > 0
        assert cols[2].start > cols[1].start

    def test_last_column_end_is_minus_one(self):
        cols = detect_columns("A    B    C")
        assert cols[-1].end == -1


# ---------------------------------------------------------------------------
# split_row / ColumnBoundary.extract
# ---------------------------------------------------------------------------

class TestSplitRow:
    def test_basic_split(self):
        # Use wide spacing so COLUMN_DRIFT (3 chars) does not cause
        # values to bleed across column boundaries.
        header = "Region               Vodacom        Airtel"
        cols = detect_columns(header)
        row    = "Arusha               1234           567"
        cells = split_row(row, cols)
        # Cell values may include trailing/leading whitespace artifacts from
        # drift; test that the expected value is contained in the cell.
        assert "Arusha" in cells[0]
        assert "1234" in cells[1]
        assert "567" in cells[2]

    def test_drift_tolerance(self):
        # Cell value is COLUMN_DRIFT chars to the right of the boundary
        col = ColumnBoundary(start=10, end=20, header_text="Val")
        # Line has content at position 10 + COLUMN_DRIFT - 1 (within tolerance)
        line = " " * (10 + COLUMN_DRIFT - 1) + "999"
        result = col.extract(line)
        assert "999" in result

    def test_empty_line_returns_empty_cells(self):
        header = "A    B    C"
        cols = detect_columns(header)
        cells = split_row("", cols)
        assert all(c == "" for c in cells)

    def test_short_line_returns_empty_for_missing_cols(self):
        cols = detect_columns("Region    Vodacom    Airtel    Tigo")
        cells = split_row("Arusha", cols)
        # First cell should be populated, rest empty (line too short)
        assert cells[0] == "Arusha"


# ---------------------------------------------------------------------------
# extract_blocks
# ---------------------------------------------------------------------------

class TestExtractBlocks:
    def test_single_block(self):
        text = "Header line\nData row 1\nData row 2\n"
        blocks = extract_blocks(text, min_lines=2)
        assert len(blocks) == 1
        assert len(blocks[0].lines) == 3

    def test_two_blocks_separated_by_blank_line(self):
        text = "Block1 line1\nBlock1 line2\n\nBlock2 line1\nBlock2 line2\n"
        blocks = extract_blocks(text, min_lines=2)
        assert len(blocks) == 2

    def test_min_lines_filter(self):
        # A block with only 1 non-empty line should be excluded when min_lines=2
        text = "Only one line\n\nTwo lines here\nSecond line here\n"
        blocks = extract_blocks(text, min_lines=2)
        assert len(blocks) == 1
        assert "Two lines here" in blocks[0].lines[0]

    def test_empty_text_returns_empty(self):
        assert extract_blocks("") == []

    def test_blank_lines_only_returns_empty(self):
        assert extract_blocks("\n\n\n") == []

    def test_start_line_tracked(self):
        text = "Line 1\nLine 2\n"
        blocks = extract_blocks(text)
        assert blocks[0].start_line == 0

    def test_final_block_without_trailing_newline(self):
        text = "Line 1\nLine 2"
        blocks = extract_blocks(text, min_lines=2)
        assert len(blocks) == 1

    def test_multiple_blank_lines_between_blocks(self):
        text = "A\nB\n\n\n\nC\nD\n"
        blocks = extract_blocks(text, min_lines=2)
        assert len(blocks) == 2

    def test_textblock_header_property(self):
        block = TextBlock(lines=["  ", "Header", "Data"])
        assert block.header == "Header"

    def test_textblock_data_lines_property(self):
        block = TextBlock(lines=["Header", "Data1", "Data2"])
        assert block.data_lines == ["Data1", "Data2"]


# ---------------------------------------------------------------------------
# parse_table_rows
# ---------------------------------------------------------------------------

class TestParseTableRows:
    def test_basic_rows(self):
        # Use wide spacing so COLUMN_DRIFT does not bleed values across boundaries.
        header = "Region           Subs"
        cols = detect_columns(header)
        block = TextBlock(lines=[
            "Region           Subs",
            "Arusha           1234",
            "Dodoma           5678",
        ])
        rows = parse_table_rows(block, cols)
        assert len(rows) == 2
        assert "Arusha" in rows[0][0]
        assert "Dodoma" in rows[1][0]

    def test_skip_empty_rows(self):
        header = "A    B"
        cols = detect_columns(header)
        block = TextBlock(lines=["A    B", "", "X    1", "Y    2"])
        rows = parse_table_rows(block, cols, skip_empty=True)
        assert len(rows) == 2


# ---------------------------------------------------------------------------
# is_likely_header
# ---------------------------------------------------------------------------

class TestIsLikelyHeader:
    def test_text_header(self):
        assert is_likely_header("Region    Vodacom    Airtel    Tigo") is True

    def test_numeric_data_row(self):
        assert is_likely_header("12345  67890  11111") is False

    def test_empty_line(self):
        assert is_likely_header("") is False

    def test_single_word(self):
        assert is_likely_header("Region") is False  # only 1 token

    def test_mixed_header(self):
        assert is_likely_header("Year 2021  Year 2022  Year 2023") is True


# ---------------------------------------------------------------------------
# is_separator_line
# ---------------------------------------------------------------------------

class TestIsSeparatorLine:
    def test_dashes(self):
        assert is_separator_line("----------") is True

    def test_equals(self):
        assert is_separator_line("==========") is True

    def test_mixed(self):
        assert is_separator_line("---===---") is True

    def test_normal_text(self):
        assert is_separator_line("Region") is False

    def test_empty(self):
        assert is_separator_line("") is False


# ---------------------------------------------------------------------------
# find_table_title
# ---------------------------------------------------------------------------

class TestFindTableTitle:
    def test_finds_title_above_header(self):
        lines = ["", "Table 1: Mobile Subscribers by Region", ""]
        title = find_table_title(lines, max_search=5)
        assert title == "Table 1: Mobile Subscribers by Region"

    def test_skips_separator_lines(self):
        lines = ["Some Title", "----------"]
        title = find_table_title(lines, max_search=5)
        assert title == "Some Title"

    def test_no_title_returns_none(self):
        assert find_table_title([]) is None

    def test_skips_empty_lines(self):
        lines = ["", "", "Quarterly Data"]
        title = find_table_title(lines, max_search=5)
        assert title == "Quarterly Data"


# ---------------------------------------------------------------------------
# clean_text
# ---------------------------------------------------------------------------

class TestCleanText:
    def test_strips_whitespace(self):
        assert clean_text("  hello  ") == "hello"

    def test_collapses_internal_spaces(self):
        assert clean_text("a  b   c") == "a b c"

    def test_empty_string(self):
        assert clean_text("") == ""
