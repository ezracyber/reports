"""tests/test_confidence.py — Unit tests for pipeline.core.confidence."""
from __future__ import annotations

import pytest
from pipeline.core.confidence import (
    ScoreSignals,
    TableScorer,
    _WEIGHTS,
    compute_score,
    row_confidence,
    score_to_verdict,
)
from pipeline.models import ConfidenceVerdict, PipelineType


# ---------------------------------------------------------------------------
# score_to_verdict — Pipeline A thresholds: block<65, review 65-79, publish>=80
# ---------------------------------------------------------------------------

class TestScoreToVerdictPipelineA:
    def test_publish_at_80(self):
        assert score_to_verdict(80.0, PipelineType.A) == ConfidenceVerdict.publish

    def test_publish_above_80(self):
        assert score_to_verdict(95.0, PipelineType.A) == ConfidenceVerdict.publish

    def test_review_at_65(self):
        assert score_to_verdict(65.0, PipelineType.A) == ConfidenceVerdict.review

    def test_review_at_79(self):
        assert score_to_verdict(79.9, PipelineType.A) == ConfidenceVerdict.review

    def test_block_at_64(self):
        assert score_to_verdict(64.9, PipelineType.A) == ConfidenceVerdict.block

    def test_block_at_zero(self):
        assert score_to_verdict(0.0, PipelineType.A) == ConfidenceVerdict.block


# ---------------------------------------------------------------------------
# score_to_verdict — Pipeline B thresholds: block<45, review 45-64, publish>=65
# ---------------------------------------------------------------------------

class TestScoreToVerdictPipelineB:
    def test_publish_at_65(self):
        assert score_to_verdict(65.0, PipelineType.B) == ConfidenceVerdict.publish

    def test_publish_above_65(self):
        assert score_to_verdict(80.0, PipelineType.B) == ConfidenceVerdict.publish

    def test_review_at_45(self):
        assert score_to_verdict(45.0, PipelineType.B) == ConfidenceVerdict.review

    def test_review_at_64(self):
        assert score_to_verdict(64.9, PipelineType.B) == ConfidenceVerdict.review

    def test_block_at_44(self):
        assert score_to_verdict(44.9, PipelineType.B) == ConfidenceVerdict.block

    def test_block_at_zero(self):
        assert score_to_verdict(0.0, PipelineType.B) == ConfidenceVerdict.block


# ---------------------------------------------------------------------------
# compute_score
# ---------------------------------------------------------------------------

class TestComputeScore:
    def test_all_ones_gives_100(self):
        signals = ScoreSignals(
            numeric_density=1.0,
            column_alignment=1.0,
            has_title=1.0,
            header_quality=1.0,
            row_count_signal=1.0,
            dimension_found=1.0,
            text_cleanliness=1.0,
            stats_page_signal=1.0,
        )
        score = compute_score(signals)
        assert score == pytest.approx(100.0)

    def test_all_zeros_gives_zero(self):
        signals = ScoreSignals(
            numeric_density=0.0,
            column_alignment=0.0,
            has_title=0.0,
            header_quality=0.0,
            row_count_signal=0.0,
            dimension_found=0.0,
            text_cleanliness=0.0,
            stats_page_signal=0.0,
        )
        score = compute_score(signals)
        assert score == pytest.approx(0.0)

    def test_adjustments_applied(self):
        signals = ScoreSignals(
            numeric_density=1.0,
            column_alignment=1.0,
            has_title=1.0,
            header_quality=1.0,
            row_count_signal=1.0,
            dimension_found=1.0,
            text_cleanliness=1.0,
            stats_page_signal=1.0,
            adjustments=[("penalty", -20.0)],
        )
        score = compute_score(signals)
        assert score == pytest.approx(80.0)

    def test_adjustments_clamped_at_minus_30(self):
        # Even with a -50 adjustment, the clamp limits it to -30
        signals = ScoreSignals(adjustments=[("big_penalty", -50.0)])
        base_score = compute_score(ScoreSignals())
        signals_clamped = ScoreSignals(adjustments=[("big_penalty", -50.0)])
        clamped_score = compute_score(signals_clamped)
        signals_exact = ScoreSignals(adjustments=[("exact_penalty", -30.0)])
        exact_score = compute_score(signals_exact)
        assert clamped_score == pytest.approx(exact_score)

    def test_score_never_below_zero(self):
        signals = ScoreSignals(
            numeric_density=0.0,
            column_alignment=0.0,
            has_title=0.0,
            header_quality=0.0,
            row_count_signal=0.0,
            dimension_found=0.0,
            text_cleanliness=0.0,
            stats_page_signal=0.0,
            adjustments=[("max_penalty", -30.0)],
        )
        assert compute_score(signals) >= 0.0

    def test_score_never_above_100(self):
        signals = ScoreSignals(
            numeric_density=1.0,
            column_alignment=1.0,
            has_title=1.0,
            header_quality=1.0,
            row_count_signal=1.0,
            dimension_found=1.0,
            text_cleanliness=1.0,
            stats_page_signal=1.0,
            adjustments=[("bonus", 30.0)],
        )
        assert compute_score(signals) <= 100.0

    def test_weights_sum_to_one(self):
        """Verify the weights invariant is enforced."""
        assert abs(sum(_WEIGHTS.values()) - 1.0) < 1e-9

    def test_partial_signals(self):
        # Only numeric_density=1.0 (weight 0.25), rest zero
        # text_cleanliness defaults to 1.0 in ScoreSignals
        signals = ScoreSignals(
            numeric_density=1.0,
            column_alignment=0.0,
            has_title=0.0,
            header_quality=0.0,
            row_count_signal=0.0,
            dimension_found=0.0,
            text_cleanliness=0.0,
            stats_page_signal=0.0,
        )
        score = compute_score(signals)
        # 1.0 * 0.25 * 100 = 25.0
        assert score == pytest.approx(25.0)


# ---------------------------------------------------------------------------
# row_confidence
# ---------------------------------------------------------------------------

class TestRowConfidence:
    def test_perfect_row(self):
        # Exact column count + numeric in non-first column → 50 + 20 + 30 = 100
        cells = ["Arusha", "1234", "5678", "9012"]
        score = row_confidence(cells, n_expected=4)
        assert score == pytest.approx(100.0)

    def test_empty_row(self):
        assert row_confidence([], n_expected=4) == 0.0

    def test_all_blank_cells(self):
        assert row_confidence(["", "", ""], n_expected=3) == 0.0

    def test_column_count_mismatch_penalty(self):
        # 3 cells, expected 6 → -15 penalty on column count
        cells = ["Arusha", "1234", "5678"]
        score_exact = row_confidence(["Arusha", "1234", "5678"], n_expected=3)
        score_mismatch = row_confidence(["Arusha", "1234", "5678"], n_expected=6)
        assert score_mismatch < score_exact

    def test_off_by_one_column(self):
        # 3 cells, expected 4 → +10 (off by 1 tolerance)
        cells = ["Region", "1234", "5678"]
        score = row_confidence(cells, n_expected=4)
        assert score == pytest.approx(50.0 + 10.0 + 30.0)

    def test_no_numeric_penalty(self):
        # All text, no numerics in non-first columns
        cells = ["Region", "Vodacom", "Airtel"]
        score = row_confidence(cells, n_expected=3)
        assert score == pytest.approx(50.0 + 20.0 - 10.0)

    def test_score_clamped_to_zero_to_100(self):
        for cells, n in [
            (["a"], 100),  # extreme mismatch
            (["a", "1", "2", "3", "4", "5"], 1),
        ]:
            s = row_confidence(cells, n)
            assert 0.0 <= s <= 100.0


# ---------------------------------------------------------------------------
# TableScorer integration
# ---------------------------------------------------------------------------

class TestTableScorer:
    def _make_scorer(self, rows, n_columns, **kwargs) -> TableScorer:
        return TableScorer(
            pipeline_type=PipelineType.A,
            rows=rows,
            n_columns=n_columns,
            **kwargs,
        )

    def test_high_quality_table_publishes(self):
        rows = [
            ["Arusha", "12345", "67890"],
            ["Dodoma", "23456", "78901"],
            ["Mwanza", "34567", "89012"],
            ["Tanga",  "45678", "90123"],
            ["Mbeya",  "56789", "01234"],
        ]
        scorer = self._make_scorer(
            rows=rows,
            n_columns=3,
            title="Mobile Subscribers by Region",
            header_line="Region    Vodacom    Airtel",
            dimension_keys_found=["region"],
            is_stats_page=True,
        )
        score, verdict, _ = scorer.score()
        assert verdict == ConfidenceVerdict.publish
        assert score >= 80.0

    def test_no_rows_gives_low_score(self):
        scorer = self._make_scorer(rows=[], n_columns=3)
        score, verdict, _ = scorer.score()
        assert verdict == ConfidenceVerdict.block

    def test_single_column_gets_adjustment_penalty(self):
        rows = [["Item 1"], ["Item 2"], ["Item 3"]]
        scorer = self._make_scorer(rows=rows, n_columns=1)
        score, verdict, _ = scorer.score()
        # too_few_columns penalty of -20 should fire
        assert verdict == ConfidenceVerdict.block

    def test_returns_three_tuple(self):
        scorer = self._make_scorer(rows=[["A", "1"]], n_columns=2)
        result = scorer.score()
        assert len(result) == 3
        score, verdict, signals = result
        assert isinstance(score, float)
        assert isinstance(verdict, ConfidenceVerdict)
        assert isinstance(signals, ScoreSignals)
