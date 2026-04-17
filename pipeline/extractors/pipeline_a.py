"""
pipeline/extractors/pipeline_a.py — Pipeline A extractor.

Pipeline A targets post-2020 TCRA quarterly statistics reports that were
generated from Word and contain selectable (machine-readable) text.

Extraction chain:
    pdftotext -layout → iter_pages → extract_blocks → detect_columns
    → parse_table_rows → build_dimensions → TableScorer.score
    → DatasetPayload list → WritePayload → write_report(session, payload)

CLI smoke test:
    cd /var/www/reports
    .venv/bin/python pipeline/extractors/pipeline_a.py tests/fixtures/tcra_q3_2023.pdf

Programmatic:
    from pipeline.extractors.pipeline_a import run
    report_id, run_id = run(pdf_path, session)
    session.commit()
"""
from __future__ import annotations

import glob
import logging
import os
import shutil
import subprocess
import tempfile
import time
from typing import Optional

from sqlalchemy.orm import Session

from pipeline.core.confidence import TableScorer, row_confidence
from pipeline.core.db_writer import (
    DatapointPayload,
    DatasetPayload,
    WritePayload,
    check_pipeline_not_running,
    write_report,
)
from pipeline.core.dimension_keys import (
    ALLOWED_KEYS,
    build_dimensions,
    canonicalise_key,
)
from pipeline.core.region_detector import (
    RegionMatchType,
    detect_regional_table,
    normalise_region_name,
)
from pipeline.core.text_utils import (
    clean_numeric,
    clean_text,
    detect_columns,
    extract_blocks,
    find_table_title,
    is_likely_header,
    is_separator_line,
    iter_pages,
    parse_table_rows,
)
from pipeline.models import ConfidenceVerdict, PipelineType

logger = logging.getLogger(__name__)

# Persistent storage for extracted page images.
# Resolved relative to this file's location: pipeline/extractors/ → project root → assets/
_PROJECT_ROOT = os.path.normpath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
)
REPORTS_ASSETS_DIR = os.path.join(_PROJECT_ROOT, "assets", "page_images")


# ---------------------------------------------------------------------------
# Public interface
# ---------------------------------------------------------------------------

def run(pdf_path: str, session: Session) -> tuple[int, int]:
    """Extract a Pipeline A PDF and write all detected tables to the database.

    Args:
        pdf_path: Absolute or relative path to a post-2020 TCRA statistics PDF.
        session:  SQLAlchemy session — caller must call session.commit() after return.

    Returns:
        (report_id, pipeline_run_id)

    Raises:
        PipelineBusyError:             If another pipeline run is already in progress.
        subprocess.CalledProcessError: If pdftotext or pdftoppm fails.
        FileNotFoundError:             If pdf_path does not exist.
    """
    abs_path = os.path.abspath(pdf_path)
    if not os.path.exists(abs_path):
        raise FileNotFoundError(f"PDF not found: {abs_path}")

    check_pipeline_not_running(session)
    logger.info("Pipeline A: starting extraction for %s", abs_path)

    text = _run_pdftotext(abs_path)

    tmp_dir = tempfile.mkdtemp(prefix="tcra_pages_")
    try:
        asset_paths = _run_pdftoppm(abs_path, tmp_dir)

        # Move images from the temporary directory to persistent storage BEFORE
        # calling write_report(). The temp dir is deleted in the finally block —
        # if we stored the tmp paths in the DB they would point to deleted files.
        persistent_paths = _persist_page_images(asset_paths, abs_path)

        datasets = _extract_datasets(text)
        title_en = _extract_report_title(text)

        logger.info(
            "Pipeline A: %d dataset(s) extracted from %s",
            len(datasets), os.path.basename(abs_path),
        )

        payload = WritePayload(
            pipeline_type=PipelineType.A,
            file_path=abs_path,
            title_en=title_en,
            datasets=datasets,
            asset_paths=persistent_paths,
        )

        report_id, run_id = write_report(session, payload)
        logger.info("Pipeline A: wrote report_id=%d run_id=%d", report_id, run_id)
        return report_id, run_id

    finally:
        # Only delete the temp dir — persistent_paths are safe in REPORTS_ASSETS_DIR.
        shutil.rmtree(tmp_dir, ignore_errors=True)


# ---------------------------------------------------------------------------
# Asset persistence helpers
# ---------------------------------------------------------------------------

def _persist_page_images(tmp_paths: list[str], pdf_path: str) -> list[str]:
    """Move page images from a temporary directory to permanent storage.

    Creates a subdirectory under REPORTS_ASSETS_DIR named after the PDF basename
    with a timestamp suffix to avoid collisions. Returns sorted list of new paths.

    Args:
        tmp_paths: Sorted list of page image paths in the temp directory.
        pdf_path:  Source PDF path — used to derive the destination dir name.

    Returns:
        Sorted list of persistent image paths (same order as tmp_paths).
    """
    pdf_slug = os.path.splitext(os.path.basename(pdf_path))[0]
    # Timestamp suffix prevents collision if the same PDF is reprocessed
    dest_dir = os.path.join(REPORTS_ASSETS_DIR, f"{pdf_slug}_{int(time.time())}")
    os.makedirs(dest_dir, exist_ok=True)

    persistent: list[str] = []
    for src in sorted(tmp_paths):
        dst = os.path.join(dest_dir, os.path.basename(src))
        shutil.move(src, dst)
        persistent.append(dst)

    logger.info("Persisted %d page images to %s", len(persistent), dest_dir)
    return persistent


# ---------------------------------------------------------------------------
# Subprocess helpers
# ---------------------------------------------------------------------------

def _run_pdftotext(pdf_path: str) -> str:
    """Run pdftotext -layout and return the full text output."""
    result = subprocess.run(
        ["pdftotext", "-layout", pdf_path, "-"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    return result.stdout


def _run_pdftoppm(pdf_path: str, tmp_dir: str) -> list[str]:
    """Render all pages to JPEG images. Returns sorted list of image paths.

    Naming convention: page-001.jpg, page-002.jpg, ... (zero-padded by pdftoppm).
    """
    prefix = os.path.join(tmp_dir, "page")
    subprocess.run(
        ["pdftoppm", "-jpeg", "-r", "150", pdf_path, prefix],
        capture_output=True,
        check=True,
    )
    return sorted(glob.glob(os.path.join(tmp_dir, "page-*.jpg")))


# ---------------------------------------------------------------------------
# Dataset extraction
# ---------------------------------------------------------------------------

def _extract_datasets(text: str) -> list[DatasetPayload]:
    """Parse all pages and return DatasetPayload objects for each detected table."""
    datasets: list[DatasetPayload] = []

    for page_num, page_text in iter_pages(text):
        page_lines = page_text.splitlines()
        blocks = extract_blocks(page_text, min_lines=2)

        for block in blocks:
            header_line = block.header
            if not header_line.strip():
                continue
            if is_separator_line(header_line):
                continue
            if not is_likely_header(header_line):
                continue

            columns = detect_columns(header_line)
            if len(columns) < 2:
                continue

            rows = parse_table_rows(block, columns)
            if not rows:
                continue

            # Find title from lines above this block on the same page
            lines_before = page_lines[max(0, block.start_line - 8):block.start_line]
            title = find_table_title(lines_before, max_search=5)

            ds = _build_dataset(
                header_line=header_line,
                columns=columns,
                rows=rows,
                page_number=page_num,
                title=title,
            )
            if ds is not None:
                datasets.append(ds)

    return datasets


def _build_dataset(
    header_line: str,
    columns,
    rows: list[list[str]],
    page_number: int,
    title: Optional[str],
) -> Optional[DatasetPayload]:
    """Build a DatasetPayload from a detected table block.

    Returns None if the confidence scorer verdict is 'block'.
    """
    col_headers = [col.header_text for col in columns]
    n_cols = len(col_headers)

    # Classify columns: dimension vs metric.
    # A column is a dimension if its header canonicalises to an ALLOWED_KEY.
    col_is_dim: list[bool] = [
        canonicalise_key(h) in ALLOWED_KEYS for h in col_headers
    ]

    # If no column is recognised as a dimension, treat the first as the label.
    if not any(col_is_dim) and col_headers:
        col_is_dim[0] = True

    # Detect regional structure (regions as column headers or row labels)
    region_match = detect_regional_table(header_line, rows)

    dim_keys_found: list[str] = []
    for h, is_dim in zip(col_headers, col_is_dim):
        if is_dim:
            k = canonicalise_key(h)
            if k not in dim_keys_found:
                dim_keys_found.append(k)
    if region_match.is_regional and "region" not in dim_keys_found:
        dim_keys_found.append("region")

    # Build datapoints
    datapoints: list[DatapointPayload] = []

    for row in rows:
        if len(row) < 2:
            continue

        # Base dimensions from dim-classified columns
        raw_dims: dict[str, str] = {}
        for i, (h, is_dim) in enumerate(zip(col_headers, col_is_dim)):
            if is_dim and i < len(row) and row[i].strip():
                raw_dims[h] = row[i]
        base_dims = build_dimensions(raw_dims)

        rc = row_confidence(row, n_cols)

        # One datapoint per metric (non-dim) column
        for i, (h, is_dim) in enumerate(zip(col_headers, col_is_dim)):
            if is_dim:
                continue
            if i >= len(row):
                continue
            cell = row[i].strip()
            if not cell:
                continue

            numeric_val = clean_numeric(cell)

            # For region-as-header tables, inject the column's region into dims
            col_dims = dict(base_dims)
            if region_match.match_type == RegionMatchType.header_columns:
                r = normalise_region_name(h)
                if r:
                    col_dims["region"] = r

            datapoints.append(DatapointPayload(
                metric_name=clean_text(h)[:512],
                metric_value=numeric_val,
                metric_value_raw=cell[:255],
                metric_unit=None,
                dimensions=col_dims,
                row_confidence=rc,
            ))

    if not datapoints:
        return None

    # Score
    scorer = TableScorer(
        pipeline_type=PipelineType.A,
        rows=rows,
        n_columns=n_cols,
        title=title,
        header_line=header_line,
        dimension_keys_found=dim_keys_found,
        is_stats_page=True,
    )
    score, verdict, _ = scorer.score()

    if verdict == ConfidenceVerdict.block:
        logger.debug(
            "Skipping low-confidence block: score=%.1f page=%d title=%r",
            score, page_number, title,
        )
        return None

    return DatasetPayload(
        table_name=title or f"Table (page {page_number})",
        page_number=page_number,
        confidence_score=score,
        confidence_verdict=verdict,
        column_headers={str(i): h for i, h in enumerate(col_headers)},
        datapoints=datapoints,
        row_count=len(rows),
    )


# ---------------------------------------------------------------------------
# Report title detection
# ---------------------------------------------------------------------------

def _extract_report_title(text: str) -> Optional[str]:
    """Extract a title from the first page of the PDF.

    Returns the first line on page 1 that looks like a title:
    10–200 chars, ≥40% alphabetic, not a table header.
    """
    for _, page_text in iter_pages(text):
        for line in page_text.splitlines()[:30]:
            stripped = line.strip()
            if not stripped or len(stripped) < 10 or len(stripped) > 200:
                continue
            if sum(c.isalpha() for c in stripped) / len(stripped) < 0.4:
                continue
            return stripped
        break
    return None


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import sys
    import logging as _logging
    from pipeline.core.db_writer import make_session

    _logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-5s %(name)s: %(message)s",
    )

    if len(sys.argv) < 2:
        print("Usage: python pipeline/extractors/pipeline_a.py <path/to/report.pdf>")
        sys.exit(1)

    pdf_path = sys.argv[1]
    session = make_session()
    try:
        report_id, run_id = run(pdf_path, session)
        session.commit()
        print(f"report_id={report_id}  run_id={run_id}")
    except Exception as exc:
        session.rollback()
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)
    finally:
        session.close()
