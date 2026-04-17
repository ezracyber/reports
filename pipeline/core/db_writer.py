"""
pipeline/core/db_writer.py — Atomic SQLAlchemy transaction writer.

Writes a fully extracted report (datasets + datapoints + assets) in a single
database transaction. On any failure the whole transaction is rolled back —
no partial data ever reaches the DB.

Usage:
    from pipeline.core.db_writer import write_report, WritePayload, DatasetPayload

    payload = WritePayload(
        source_url="https://tcra.go.tz/...",
        title_en="Q3 2024 Telecom Statistics",
        pipeline_type=PipelineType.A,
        datasets=[
            DatasetPayload(
                table_name="Mobile Subscribers by Region",
                page_number=3,
                confidence_score=87.5,
                confidence_verdict=ConfidenceVerdict.publish,
                column_headers={"0": "Region", "1": "Vodacom", "2": "Airtel"},
                datapoints=[...],
            )
        ],
        asset_paths=["/var/www/reports/assets/report_1/page-001.jpg"],
    )

    with SessionLocal() as session:
        report_id, run_id = write_report(session, payload)
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from pipeline.models import (
    AdminAction,
    ConfidenceVerdict,
    Dataset,
    Datapoint,
    PipelineRun,
    PipelineStatus,
    PipelineType,
    Report,
    ReportAsset,
)


# ---------------------------------------------------------------------------
# Payload dataclasses (what callers pass in)
# ---------------------------------------------------------------------------

@dataclass
class DatapointPayload:
    metric_name: str
    dimensions: dict[str, Any]
    metric_value: Optional[float] = None
    metric_value_raw: Optional[str] = None
    metric_unit: Optional[str] = None
    row_confidence: Optional[float] = None


@dataclass
class DatasetPayload:
    table_name: str
    confidence_score: float
    confidence_verdict: ConfidenceVerdict
    datapoints: list[DatapointPayload] = field(default_factory=list)
    table_name_sw: Optional[str] = None
    page_number: Optional[int] = None
    table_index_on_page: int = 0
    row_count: int = 0
    column_headers: Optional[dict[str, Any]] = None


@dataclass
class WritePayload:
    pipeline_type: PipelineType
    datasets: list[DatasetPayload] = field(default_factory=list)
    asset_paths: list[str] = field(default_factory=list)   # absolute file paths
    title_en: Optional[str] = None
    title_sw: Optional[str] = None
    source_url: Optional[str] = None
    publication_date: Optional[datetime] = None
    file_path: Optional[str] = None           # local path of the source PDF
    paired_report_id: Optional[int] = None


# ---------------------------------------------------------------------------
# Session factory helper (callers may also pass in a session directly)
# ---------------------------------------------------------------------------

def make_session(database_url: Optional[str] = None) -> Session:
    """Create a SQLAlchemy session from DATABASE_URL env var or explicit URL.

    Callers that already have a session should pass it to write_report() directly.
    """
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    url = database_url or os.environ.get("DATABASE_URL")
    if not url:
        raise RuntimeError(
            "DATABASE_URL not set. "
            "Pass database_url explicitly or set the DATABASE_URL env var."
        )
    engine = create_engine(url, pool_pre_ping=True)
    SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)
    return SessionLocal()


# ---------------------------------------------------------------------------
# Concurrency guard
# ---------------------------------------------------------------------------

class PipelineBusyError(RuntimeError):
    """Raised when a pipeline run is already in progress (HTTP 429 equivalent)."""
    pass


def check_pipeline_not_running(session: Session) -> None:
    """Raise PipelineBusyError if any pipeline_run has status='running'.

    Callers should call this before starting a new pipeline run.
    """
    stmt = select(PipelineRun).where(PipelineRun.status == PipelineStatus.running)
    existing = session.execute(stmt).scalar_one_or_none()
    if existing:
        raise PipelineBusyError(
            f"Pipeline run #{existing.id} is already running "
            f"(started {existing.started_at.isoformat()}). "
            "Wait for it to finish or mark it as aborted."
        )


# ---------------------------------------------------------------------------
# Main writer
# ---------------------------------------------------------------------------

def write_report(
    session: Session,
    payload: WritePayload,
    *,
    check_duplicate: bool = True,
) -> tuple[int, Optional[int]]:
    """Write a fully extracted report to the database in a single transaction.

    Creates:
        - 1 Report row
        - N Dataset rows (one per extracted table)
        - M Datapoint rows (one per data cell/metric)
        - K ReportAsset rows (one per extracted page image)
        - 1 PipelineRun row (status=success)

    Args:
        session:         SQLAlchemy session (caller manages commit/rollback scope).
        payload:         WritePayload with all extracted data.
        check_duplicate: If True, skip write if a report with the same file hash
                         already exists (returns existing IDs).

    Returns:
        (report_id, pipeline_run_id)

    Raises:
        PipelineBusyError: If another pipeline run is in progress.
        Exception:         Any DB error — transaction is NOT committed here,
                           caller must handle rollback.
    """
    # --- Compute file hash ---
    file_hash = None
    if payload.file_path and os.path.exists(payload.file_path):
        file_hash = _sha256(payload.file_path)
        file_size = os.path.getsize(payload.file_path)
    else:
        file_size = None

    # --- Duplicate check ---
    if check_duplicate and file_hash:
        existing = session.execute(
            select(Report).where(Report.file_hash_sha256 == file_hash)
        ).scalar_one_or_none()
        if existing:
            # Find the associated pipeline run
            run = session.execute(
                select(PipelineRun)
                .where(PipelineRun.report_id == existing.id)
                .order_by(PipelineRun.id.desc())
            ).scalar_one_or_none()
            return existing.id, (run.id if run else None)

    # --- Create pipeline_run (status=running) ---
    run = PipelineRun(
        pipeline_type=payload.pipeline_type,
        status=PipelineStatus.running,
        started_at=datetime.now(tz=timezone.utc),
    )
    session.add(run)
    session.flush()   # get run.id

    try:
        # --- Create report ---
        report = Report(
            title_en=payload.title_en,
            title_sw=payload.title_sw,
            source_url=payload.source_url,
            publication_date=payload.publication_date,
            pipeline_type=payload.pipeline_type,
            file_hash_sha256=file_hash,
            file_size_bytes=file_size,
            paired_report_id=payload.paired_report_id,
        )
        session.add(report)
        session.flush()   # get report.id

        run.report_id = report.id

        # --- Create datasets + datapoints ---
        total_datasets = 0
        total_datapoints = 0

        for ds_payload in payload.datasets:
            dataset = Dataset(
                report_id=report.id,
                table_name=ds_payload.table_name,
                table_name_sw=ds_payload.table_name_sw,
                page_number=ds_payload.page_number,
                table_index_on_page=ds_payload.table_index_on_page,
                confidence_score=ds_payload.confidence_score,
                confidence_verdict=ds_payload.confidence_verdict,
                row_count=ds_payload.row_count or len(ds_payload.datapoints),
                column_headers=ds_payload.column_headers,
                is_published=(ds_payload.confidence_verdict == ConfidenceVerdict.publish),
            )
            session.add(dataset)
            session.flush()   # get dataset.id

            for dp_payload in ds_payload.datapoints:
                dp = Datapoint(
                    dataset_id=dataset.id,
                    metric_name=dp_payload.metric_name,
                    metric_value=dp_payload.metric_value,
                    metric_value_raw=dp_payload.metric_value_raw,
                    metric_unit=dp_payload.metric_unit,
                    dimensions=dp_payload.dimensions,
                    row_confidence=dp_payload.row_confidence,
                )
                session.add(dp)
                total_datapoints += 1

            total_datasets += 1

        # --- Create report assets ---
        for page_num, asset_path in enumerate(_parse_asset_paths(payload.asset_paths), start=1):
            stat = None
            if os.path.exists(asset_path):
                stat = os.stat(asset_path)
            asset = ReportAsset(
                report_id=report.id,
                page_number=page_num,
                file_path=asset_path,
                file_size_bytes=stat.st_size if stat else None,
            )
            session.add(asset)

        # --- Finalise pipeline_run ---
        run.status = PipelineStatus.success
        run.finished_at = datetime.now(tz=timezone.utc)
        run.datasets_created = total_datasets
        run.datapoints_created = total_datapoints

        session.flush()
        return report.id, run.id

    except Exception as exc:
        # Mark the run as failed before re-raising
        # (session may be in a bad state — best-effort update only)
        try:
            run.status = PipelineStatus.failed
            run.finished_at = datetime.now(tz=timezone.utc)
            # Store a sanitised summary — raw exception strings from SQLAlchemy/
            # psycopg2 can contain SQL text, column names, or partial row data.
            # Log the full exception server-side; persist only the type + short message.
            import logging as _logging
            _logging.getLogger(__name__).exception("Pipeline run #%s failed", run.id)
            _safe_msg = f"{type(exc).__name__}: {str(exc)[:200]}"
            run.error_message = _safe_msg[:2000]
            session.flush()
        except Exception as inner_exc:
            # Best-effort: if the session is already invalid the flush above will fail.
            # Log it so the root cause is still visible, but always re-raise the original.
            import logging as _inner_log
            _inner_log.getLogger(__name__).warning(
                "Could not persist failed-run status for run #%s: %s",
                getattr(run, "id", "?"), inner_exc,
            )
        raise


def _parse_asset_paths(paths: list[str]) -> list[str]:
    """Sort asset paths so page numbers come out in order.

    pdftoppm generates files like: report-001.jpg, report-002.jpg ...
    Sorting alphabetically gives correct page order.
    """
    return sorted(paths)


def _sha256(file_path: str, chunk_size: int = 65536) -> str:
    """Compute SHA-256 hash of a file."""
    h = hashlib.sha256()
    with open(file_path, "rb") as f:
        while chunk := f.read(chunk_size):
            h.update(chunk)
    return h.hexdigest()


# ---------------------------------------------------------------------------
# Health check helpers (used by GET /api/health/scraper)
# ---------------------------------------------------------------------------

def get_scraper_health(session: Session) -> dict:
    """Return health info for the scraper health check endpoint.

    Response shape (matches design doc spec):
        {
            "status": "ok" | "error",
            "last_run": "<ISO8601>" | null,
            "last_success": "<ISO8601>" | null,
            "message": "<str>"
        }
    """
    # Last run (any status)
    last_run = session.execute(
        select(PipelineRun).order_by(PipelineRun.id.desc()).limit(1)
    ).scalar_one_or_none()

    # Last successful run
    last_success = session.execute(
        select(PipelineRun)
        .where(PipelineRun.status == PipelineStatus.success)
        .order_by(PipelineRun.id.desc())
        .limit(1)
    ).scalar_one_or_none()

    if last_run is None:
        return {
            "status": "error",
            "last_run": None,
            "last_success": None,
            "message": "Scraper has never run.",
        }

    is_error = last_run.status in (PipelineStatus.failed, PipelineStatus.aborted)

    return {
        "status": "error" if is_error else "ok",
        "last_run": last_run.started_at.isoformat() if last_run.started_at else None,
        "last_success": (
            last_success.started_at.isoformat()
            if last_success and last_success.started_at
            else None
        ),
        # Return a generic message — do NOT expose error_message (may contain
        # internal exception text, SQL fragments, or partial data from SQLAlchemy).
        # The full error is already logged server-side in write_report().
        "message": "Last run failed." if is_error else "OK",
    }
