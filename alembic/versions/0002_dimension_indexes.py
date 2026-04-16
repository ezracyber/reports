"""Add functional expression indexes for common JSONB dimension queries.

Revision ID: 0002
Revises: 0001
Create Date: 2026-04-17

Background
----------
The GIN index on datapoint.dimensions (created in 0001) supports containment
and existence operators (@>, ?, ?|, ?&) but NOT the ->> text-extraction operator.

Queries of the form:
    WHERE dimensions->>'region' = 'Arusha'

will seq-scan the datapoint table unless a separate functional btree index exists
for each key. This migration adds btree expression indexes for the four most-queried
dimension keys in TCRA statistics tables: region, operator, technology, and year.

If new dimension keys become common, add expression indexes here rather than
trying to use the GIN index for ->> equality queries.

Note: Alembic's op.create_index() does not support PostgreSQL expression indexes
directly (it quotes the expression as a column name). Use op.execute() with raw
CREATE INDEX ... ON ... ((expr)) syntax instead.
"""
from __future__ import annotations

from alembic import op


# revision identifiers, used by Alembic.
revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Functional btree indexes for the four most-queried dimension keys.
    # Each index covers WHERE dimensions->>'<key>' = '<value>' and
    # ORDER BY dimensions->>'<key>' queries.
    # Double parentheses around the expression are required by PostgreSQL
    # to distinguish functional index from a column name.
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_dp_dim_region ON datapoint ((dimensions->>'region'))"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_dp_dim_operator ON datapoint ((dimensions->>'operator'))"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_dp_dim_technology ON datapoint ((dimensions->>'technology'))"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_dp_dim_year ON datapoint ((dimensions->>'year'))"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_dp_dim_year")
    op.execute("DROP INDEX IF EXISTS ix_dp_dim_technology")
    op.execute("DROP INDEX IF EXISTS ix_dp_dim_operator")
    op.execute("DROP INDEX IF EXISTS ix_dp_dim_region")
