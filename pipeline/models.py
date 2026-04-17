"""
pipeline/models.py — SQLAlchemy ORM models for the TCRA Open Data Portal.

Tables:
    report          — one row per TCRA PDF ingested
    dataset         — one extracted table per report (may be many per report)
    datapoint       — individual data rows; dimensions stored as JSONB
    report_asset    — images extracted from PDF pages (pdftoppm output)
    pipeline_run    — audit log of every pipeline execution
    admin_action_log — audit log of every admin action (approve, reject, delete)

Enum strategy: native_enum=False throughout.
Enums are stored as VARCHAR and validated at the Python/ORM layer.
This avoids PostgreSQL-level named type conflicts during migrations.
"""

from __future__ import annotations

import enum
from datetime import datetime
from typing import Any, Dict, Optional

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


# ---------------------------------------------------------------------------
# Base
# ---------------------------------------------------------------------------

class Base(DeclarativeBase):
    pass


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------

class PipelineType(str, enum.Enum):
    A = "A"   # post-2020 Word-generated PDFs (selectable text, high confidence)
    B = "B"   # pre-2020 Excel-printed PDFs (lower confidence)


class ConfidenceVerdict(str, enum.Enum):
    publish = "publish"   # Pipeline A >= 80, Pipeline B >= 65
    review  = "review"    # Pipeline A 65-79, Pipeline B 45-64
    block   = "block"     # Pipeline A < 65,  Pipeline B < 45


class PipelineStatus(str, enum.Enum):
    running  = "running"
    success  = "success"
    failed   = "failed"
    aborted  = "aborted"


class AdminAction(str, enum.Enum):
    approve  = "approve"
    reject   = "reject"
    delete   = "delete"
    override = "override"   # manual confidence override


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _enum(py_enum, length=20):
    """Return a SQLAlchemy Enum configured for VARCHAR storage (no PG type objects)."""
    return Enum(py_enum, native_enum=False, length=length)


# ---------------------------------------------------------------------------
# report
# ---------------------------------------------------------------------------

class Report(Base):
    """One row per TCRA PDF source file ingested into the system."""

    __tablename__ = "report"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)

    title_en: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    title_sw: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    source_url: Mapped[Optional[str]] = mapped_column(String(2048), nullable=True)
    publication_date: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    pipeline_type: Mapped[PipelineType] = mapped_column(_enum(PipelineType), nullable=False)

    file_hash_sha256: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    file_size_bytes: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)

    # Bilingual pairing — SW PDF matched to this EN report by pdf_matcher.py
    paired_report_id: Mapped[Optional[int]] = mapped_column(
        BigInteger, ForeignKey("report.id", ondelete="SET NULL"), nullable=True
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    # Relationships
    datasets: Mapped[list["Dataset"]] = relationship(
        "Dataset", back_populates="report", cascade="all, delete-orphan"
    )
    assets: Mapped[list["ReportAsset"]] = relationship(
        "ReportAsset", back_populates="report", cascade="all, delete-orphan"
    )
    pipeline_runs: Mapped[list["PipelineRun"]] = relationship(
        "PipelineRun", back_populates="report"
    )

    def __repr__(self) -> str:
        return f"<Report id={self.id} title_en={self.title_en!r}>"


# ---------------------------------------------------------------------------
# dataset
# ---------------------------------------------------------------------------

class Dataset(Base):
    """One extracted table from a report. A single PDF may yield many datasets."""

    __tablename__ = "dataset"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    report_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("report.id", ondelete="CASCADE"), nullable=False, index=True
    )

    table_name: Mapped[str] = mapped_column(String(512), nullable=False)
    table_name_sw: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    page_number: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    table_index_on_page: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    confidence_score: Mapped[float] = mapped_column(Float, nullable=False)
    confidence_verdict: Mapped[ConfidenceVerdict] = mapped_column(
        _enum(ConfidenceVerdict), nullable=False
    )
    row_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    column_headers: Mapped[Optional[Dict[str, Any]]] = mapped_column(JSONB, nullable=True)

    is_published: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    approved_by: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    approved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    report: Mapped["Report"] = relationship("Report", back_populates="datasets")
    datapoints: Mapped[list["Datapoint"]] = relationship(
        "Datapoint", back_populates="dataset", cascade="all, delete-orphan"
    )

    def __repr__(self) -> str:
        return f"<Dataset id={self.id} table_name={self.table_name!r} score={self.confidence_score}>"


# ---------------------------------------------------------------------------
# datapoint
# ---------------------------------------------------------------------------

class Datapoint(Base):
    """One data row extracted from a dataset table.

    The `dimensions` JSONB column stores all breakdown keys for this row, e.g.:
        {"region": "dar es salaam", "operator": "vodacom", "technology": "4g"}

    Keys must be lowercase canonical strings (enforced by dimension_keys.py).
    GIN index on `dimensions`. Use @> containment operator for index hits:
    e.g. WHERE dimensions @> '{"region": "Arusha"}'::jsonb — the ->> operator does NOT use this index.
    btree index on `dataset_id` covers the most common join pattern.
    """

    __tablename__ = "datapoint"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    dataset_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("dataset.id", ondelete="CASCADE"), nullable=False
    )

    metric_name: Mapped[str] = mapped_column(String(512), nullable=False)
    metric_value: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    metric_value_raw: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    metric_unit: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)

    # GIN indexed — use @> containment for index hits, not ->> equality
    dimensions: Mapped[Dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)

    row_confidence: Mapped[Optional[float]] = mapped_column(Float, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    dataset: Mapped["Dataset"] = relationship("Dataset", back_populates="datapoints")

    __table_args__ = (
        Index("ix_datapoint_dataset_id", "dataset_id"),        # btree, fast JOIN
        Index("ix_datapoint_dimensions_gin", "dimensions",
              postgresql_using="gin"),                          # GIN, fast JSONB queries
    )

    def __repr__(self) -> str:
        return f"<Datapoint id={self.id} metric={self.metric_name!r} dims={self.dimensions}>"


# ---------------------------------------------------------------------------
# report_asset
# ---------------------------------------------------------------------------

class ReportAsset(Base):
    """Image files extracted from PDF pages via pdftoppm -jpeg -r 200."""

    __tablename__ = "report_asset"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    report_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("report.id", ondelete="CASCADE"), nullable=False, index=True
    )

    page_number: Mapped[int] = mapped_column(Integer, nullable=False)
    file_path: Mapped[str] = mapped_column(String(1024), nullable=False)
    file_size_bytes: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    width_px: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    height_px: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    report: Mapped["Report"] = relationship("Report", back_populates="assets")

    __table_args__ = (
        UniqueConstraint("report_id", "page_number", name="uq_report_asset_page"),
    )

    def __repr__(self) -> str:
        return f"<ReportAsset id={self.id} report_id={self.report_id} page={self.page_number}>"


# ---------------------------------------------------------------------------
# pipeline_run
# ---------------------------------------------------------------------------

class PipelineRun(Base):
    """Audit log for every pipeline execution. Used by GET /api/health/scraper.

    Concurrency guard: check for status='running' before starting a new run.
    Return HTTP 429 if one is already in progress.
    """

    __tablename__ = "pipeline_run"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    report_id: Mapped[Optional[int]] = mapped_column(
        BigInteger, ForeignKey("report.id", ondelete="SET NULL"), nullable=True, index=True
    )

    pipeline_type: Mapped[PipelineType] = mapped_column(_enum(PipelineType), nullable=False)
    status: Mapped[PipelineStatus] = mapped_column(
        _enum(PipelineStatus), nullable=False, default=PipelineStatus.running
    )

    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    datasets_created: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    datapoints_created: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    report: Mapped[Optional["Report"]] = relationship("Report", back_populates="pipeline_runs")

    def __repr__(self) -> str:
        return f"<PipelineRun id={self.id} status={self.status} started={self.started_at}>"


# ---------------------------------------------------------------------------
# admin_action_log
# ---------------------------------------------------------------------------

class AdminActionLog(Base):
    """Immutable audit trail for all admin actions. Insert-only, never updated."""

    __tablename__ = "admin_action_log"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    dataset_id: Mapped[Optional[int]] = mapped_column(
        BigInteger, ForeignKey("dataset.id", ondelete="SET NULL"), nullable=True, index=True
    )

    action: Mapped[AdminAction] = mapped_column(_enum(AdminAction), nullable=False)
    performed_by: Mapped[str] = mapped_column(String(255), nullable=False)
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # Snapshot of confidence score at time of action (audit trail integrity)
    confidence_score_at_action: Mapped[Optional[float]] = mapped_column(Float, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    def __repr__(self) -> str:
        return f"<AdminActionLog id={self.id} action={self.action} by={self.performed_by!r}>"
