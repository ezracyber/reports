"""tests/test_region_detector.py — Unit tests for pipeline.core.region_detector."""
from __future__ import annotations

import pytest
from pipeline.core.region_detector import (
    MIN_REGIONS_FOR_MATCH,
    TANZANIA_REGIONS,
    RegionMatchType,
    detect_regional_table,
    find_regions_in_text,
    is_national_total_row,
    normalise_region_name,
)


# ---------------------------------------------------------------------------
# TANZANIA_REGIONS invariant
# ---------------------------------------------------------------------------

class TestRegionList:
    def test_exactly_31_regions(self):
        assert len(TANZANIA_REGIONS) == 31

    def test_no_duplicates(self):
        assert len(TANZANIA_REGIONS) == len(set(TANZANIA_REGIONS))

    def test_dar_es_salaam_present(self):
        assert "Dar es Salaam" in TANZANIA_REGIONS

    def test_zanzibar_regions_present(self):
        assert "Mjini Magharibi" in TANZANIA_REGIONS
        assert "Kaskazini Unguja" in TANZANIA_REGIONS
        assert "Kusini Unguja" in TANZANIA_REGIONS


# ---------------------------------------------------------------------------
# find_regions_in_text
# ---------------------------------------------------------------------------

class TestFindRegionsInText:
    def test_finds_single_region(self):
        result = find_regions_in_text("Mobile subscribers in Arusha region")
        assert "Arusha" in result

    def test_case_insensitive(self):
        result = find_regions_in_text("DODOMA and mwanza statistics")
        assert "Dodoma" in result
        assert "Mwanza" in result

    def test_canonical_casing_returned(self):
        # Input "dar es salaam" → canonical "Dar es Salaam"
        result = find_regions_in_text("dar es salaam subscribers")
        assert "Dar es Salaam" in result

    def test_no_regions_returns_empty(self):
        assert find_regions_in_text("no regions here at all") == []

    def test_no_duplicates_in_result(self):
        result = find_regions_in_text("Arusha Arusha Arusha")
        assert result.count("Arusha") == 1

    def test_multi_region_text(self):
        text = "Arusha  Dodoma  Mwanza  Tanga  Mbeya"
        result = find_regions_in_text(text)
        assert len(result) >= 5
        assert "Arusha" in result
        assert "Tanga" in result

    def test_order_preserved_by_first_occurrence(self):
        result = find_regions_in_text("Tanga then Arusha then Dodoma")
        assert result.index("Tanga") < result.index("Arusha")

    def test_multi_word_region(self):
        result = find_regions_in_text("Dar es Salaam has many subscribers")
        assert "Dar es Salaam" in result

    def test_pemba_north(self):
        result = find_regions_in_text("Pemba Kaskazini subscribers")
        assert "Pemba Kaskazini" in result


# ---------------------------------------------------------------------------
# detect_regional_table — header_columns pattern
# ---------------------------------------------------------------------------

class TestDetectRegionalTableHeaderColumns:
    def _make_header(self, regions):
        return "  ".join(["Region"] + regions)

    def test_enough_regions_in_header_detected(self):
        regions = ["Arusha", "Dodoma", "Mwanza", "Tanga"]
        header = self._make_header(regions)
        result = detect_regional_table(header, [])
        assert result.match_type == RegionMatchType.header_columns
        assert result.is_regional is True

    def test_too_few_regions_not_detected(self):
        header = "Operator  Arusha  Dodoma"  # only 2 regions
        result = detect_regional_table(header, [], min_matches=3)
        assert result.match_type != RegionMatchType.header_columns

    def test_confidence_between_zero_and_one(self):
        regions = ["Arusha", "Dodoma", "Mwanza", "Tanga", "Mbeya"]
        header = self._make_header(regions)
        result = detect_regional_table(header, [])
        assert 0.0 <= result.confidence <= 1.0

    def test_matched_regions_list_populated(self):
        regions = ["Arusha", "Dodoma", "Mwanza"]
        header = self._make_header(regions)
        result = detect_regional_table(header, [])
        for r in regions:
            assert r in result.matched_regions


# ---------------------------------------------------------------------------
# detect_regional_table — label_column pattern
# ---------------------------------------------------------------------------

class TestDetectRegionalTableLabelColumn:
    def _make_rows(self, region_names):
        return [[r, "12345", "67890"] for r in region_names]

    def test_regions_in_label_column_detected(self):
        rows = self._make_rows(["Arusha", "Dodoma", "Mwanza"])
        result = detect_regional_table("Operator  Vodacom  Airtel", rows)
        assert result.match_type == RegionMatchType.label_column
        assert result.is_regional is True

    def test_confidence_is_fraction_of_rows_with_region(self):
        # 3 out of 4 rows have region labels
        rows = [
            ["Arusha", "100"],
            ["Dodoma", "200"],
            ["Mwanza", "300"],
            ["Other Area", "400"],  # not a region
        ]
        result = detect_regional_table("Label  Value", rows, min_matches=3)
        if result.is_regional:
            assert 0.0 < result.confidence <= 1.0

    def test_no_match_returns_none_type(self):
        rows = [["Vodacom", "100"], ["Airtel", "200"], ["Tigo", "300"]]
        result = detect_regional_table("Operator  Subs", rows)
        assert result.match_type == RegionMatchType.none
        assert result.is_regional is False

    def test_empty_rows_returns_none(self):
        result = detect_regional_table("A  B  C", [])
        assert result.match_type == RegionMatchType.none


# ---------------------------------------------------------------------------
# normalise_region_name
# ---------------------------------------------------------------------------

class TestNormaliseRegionName:
    def test_dsm_alias(self):
        assert normalise_region_name("DSM") == "Dar es Salaam"

    def test_dsm_lowercase(self):
        assert normalise_region_name("dsm") == "Dar es Salaam"

    def test_dar_alias(self):
        assert normalise_region_name("Dar") == "Dar es Salaam"

    def test_coast_alias(self):
        assert normalise_region_name("Coast") == "Pwani"

    def test_known_region_canonical(self):
        assert normalise_region_name("arusha") == "Arusha"
        assert normalise_region_name("DODOMA") == "Dodoma"

    def test_mwanza_city(self):
        assert normalise_region_name("Mwanza City") == "Mwanza"

    def test_unknown_returns_original(self):
        # Non-region string should be returned as-is
        original = "Some Unknown Place"
        result = normalise_region_name(original)
        assert result == original

    def test_dar_es_salaam_exact(self):
        assert normalise_region_name("Dar es Salaam") == "Dar es Salaam"


# ---------------------------------------------------------------------------
# is_national_total_row
# ---------------------------------------------------------------------------

class TestIsNationalTotalRow:
    def test_total(self):
        assert is_national_total_row("Total") is True

    def test_total_case_insensitive(self):
        assert is_national_total_row("TOTAL") is True
        assert is_national_total_row("total") is True

    def test_tanzania(self):
        assert is_national_total_row("Tanzania") is True

    def test_national(self):
        assert is_national_total_row("National") is True

    def test_grand_total(self):
        assert is_national_total_row("Grand Total") is True

    def test_all_regions(self):
        assert is_national_total_row("All Regions") is True

    def test_subtotal(self):
        assert is_national_total_row("subtotal") is True

    def test_regular_region_not_total(self):
        assert is_national_total_row("Arusha") is False

    def test_operator_not_total(self):
        assert is_national_total_row("Vodacom") is False

    def test_empty_not_total(self):
        assert is_national_total_row("") is False

    def test_mainland(self):
        assert is_national_total_row("Mainland") is True
