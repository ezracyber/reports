"""Initial schema — all tables + indexes

Revision ID: 0001
Revises:
Create Date: 2026-04-17

Tables: report, dataset, datapoint, report_asset, pipeline_run, admin_action_log

Indexes:
    ix_datapoint_dataset_id         — btree on datapoint.dataset_id
    ix_datapoint_dimensions_gin     — GIN on datapoint.dimensions (JSONB queries)

Enum strategy: VARCHAR storage (native_enum=False) — no PostgreSQL named type
objects. Values validated at ORM layer. Avoids type-creation conflicts in
migrations and makes downgrade/upgrade cycles cleaner.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from alembic import op

revision: str = "0001"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # -------------------------------------------------------------------------
    # report
    # -------------------------------------------------------------------------
    op.create_table(
        "report",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("title_en", sa.String(512), nullable=True),
        sa.Column("title_sw", sa.String(512), nullable=True),
        sa.Column("source_url", sa.String(2048), nullable=True),
        sa.Column("publication_date", sa.DateTime(timezone=True), nullable=True),
        sa.Column("pipeline_type", sa.String(20), nullable=False),
        sa.Column("file_hash_sha256", sa.String(64), nullable=True),
        sa.Column("file_size_bytes", sa.BigInteger(), nullable=True),
        sa.Column(
            "paired_report_id",
            sa.BigInteger(),
            sa.ForeignKey("report.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )

    # -------------------------------------------------------------------------
    # dataset
    # -------------------------------------------------------------------------
    op.create_table(
        "dataset",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column(
            "report_id",
            sa.BigInteger(),
            sa.ForeignKey("report.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("table_name", sa.String(512), nullable=False),
        sa.Column("table_name_sw", sa.String(512), nullable=True),
        sa.Column("page_number", sa.Integer(), nullable=True),
        sa.Column("table_index_on_page", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("confidence_score", sa.Float(), nullable=False),
        sa.Column("confidence_verdict", sa.String(20), nullable=False),
        sa.Column("row_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("column_headers", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("is_published", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("approved_by", sa.String(255), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_dataset_report_id", "dataset", ["report_id"])

    # -------------------------------------------------------------------------
    # datapoint
    # -------------------------------------------------------------------------
    op.create_table(
        "datapoint",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column(
            "dataset_id",
            sa.BigInteger(),
            sa.ForeignKey("dataset.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("metric_name", sa.String(512), nullable=False),
        sa.Column("metric_value", sa.Float(), nullable=True),
        sa.Column("metric_value_raw", sa.String(255), nullable=True),
        sa.Column("metric_unit", sa.String(64), nullable=True),
        sa.Column(
            "dimensions",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default="{}",
        ),
        sa.Column("row_confidence", sa.Float(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    # btree — fast JOIN / filter on dataset_id
    op.create_index("ix_datapoint_dataset_id", "datapoint", ["dataset_id"])
    # GIN — fast JSONB: WHERE dimensions->>'region' = 'dar es salaam'
    op.create_index(
        "ix_datapoint_dimensions_gin",
        "datapoint",
        ["dimensions"],
        postgresql_using="gin",
    )

    # -------------------------------------------------------------------------
    # report_asset
    # -------------------------------------------------------------------------
    op.create_table(
        "report_asset",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column(
            "report_id",
            sa.BigInteger(),
            sa.ForeignKey("report.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("page_number", sa.Integer(), nullable=False),
        sa.Column("file_path", sa.String(1024), nullable=False),
        sa.Column("file_size_bytes", sa.BigInteger(), nullable=True),
        sa.Column("width_px", sa.Integer(), nullable=True),
        sa.Column("height_px", sa.Integer(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("report_id", "page_number", name="uq_report_asset_page"),
    )
    op.create_index("ix_report_asset_report_id", "report_asset", ["report_id"])

    # -------------------------------------------------------------------------
    # pipeline_run
    # -------------------------------------------------------------------------
    op.create_table(
        "pipeline_run",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column(
            "report_id",
            sa.BigInteger(),
            sa.ForeignKey("report.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("pipeline_type", sa.String(20), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="running"),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("datasets_created", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("datapoints_created", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_pipeline_run_report_id", "pipeline_run", ["report_id"])

    # -------------------------------------------------------------------------
    # admin_action_log
    # -------------------------------------------------------------------------
    op.create_table(
        "admin_action_log",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column(
            "dataset_id",
            sa.BigInteger(),
            sa.ForeignKey("dataset.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("action", sa.String(20), nullable=False),
        sa.Column("performed_by", sa.String(255), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("confidence_score_at_action", sa.Float(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_admin_action_log_dataset_id", "admin_action_log", ["dataset_id"])


def downgrade() -> None:
    op.drop_index("ix_admin_action_log_dataset_id", table_name="admin_action_log")
    op.drop_table("admin_action_log")
    op.drop_index("ix_pipeline_run_report_id", table_name="pipeline_run")
    op.drop_table("pipeline_run")
    op.drop_index("ix_report_asset_report_id", table_name="report_asset")
    op.drop_table("report_asset")
    op.drop_index("ix_datapoint_dimensions_gin", table_name="datapoint")
    op.drop_index("ix_datapoint_dataset_id", table_name="datapoint")
    op.drop_table("datapoint")
    op.drop_index("ix_dataset_report_id", table_name="dataset")
    op.drop_table("dataset")
    op.drop_table("report")
