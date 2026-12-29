"""Widen health_check_status, executed_by, and audit actor columns to VARCHAR(255).

Prevents PostgreSQL truncation/StringDataRightTruncation errors after a patch
has already been applied (e.g. long DNS error messages or long operator names).

Revision ID: 0002_widen_columns
Revises: 0001_initial_schema
Create Date: 2026-12-29
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0002_widen_columns"
down_revision: Union[str, None] = "0001_initial_schema"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("verification_records") as batch_op:
        batch_op.alter_column(
            "health_check_status",
            existing_type=sa.String(length=60),
            type_=sa.String(length=255),
            existing_nullable=False,
        )
    with op.batch_alter_table("remediation_records") as batch_op:
        batch_op.alter_column(
            "executed_by",
            existing_type=sa.String(length=120),
            type_=sa.String(length=255),
            existing_nullable=False,
        )
    with op.batch_alter_table("audit_logs") as batch_op:
        batch_op.alter_column(
            "actor",
            existing_type=sa.String(length=120),
            type_=sa.String(length=255),
            existing_nullable=False,
        )


def downgrade() -> None:
    with op.batch_alter_table("audit_logs") as batch_op:
        batch_op.alter_column(
            "actor",
            existing_type=sa.String(length=255),
            type_=sa.String(length=120),
            existing_nullable=False,
        )
    with op.batch_alter_table("remediation_records") as batch_op:
        batch_op.alter_column(
            "executed_by",
            existing_type=sa.String(length=255),
            type_=sa.String(length=120),
            existing_nullable=False,
        )
    with op.batch_alter_table("verification_records") as batch_op:
        batch_op.alter_column(
            "health_check_status",
            existing_type=sa.String(length=255),
            type_=sa.String(length=60),
            existing_nullable=False,
        )
