"""Add SP-05 Phase 3 audit fields (dry-run result, revisions, diff_text).

Revision ID: 0003_sp05_audit_fields
Revises: 0002_widen_columns
Create Date: 2026-12-29
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0003_sp05_audit_fields"
down_revision: Union[str, None] = "0002_widen_columns"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("recommendations") as batch_op:
        batch_op.add_column(
            sa.Column("dry_run_passed", sa.Boolean(), nullable=False, server_default=sa.text("false"))
        )
        batch_op.add_column(
            sa.Column("dry_run_message", sa.String(length=255), nullable=False, server_default="")
        )
    with op.batch_alter_table("remediation_records") as batch_op:
        batch_op.add_column(
            sa.Column("revision_before", sa.String(length=40), nullable=False, server_default="")
        )
        batch_op.add_column(
            sa.Column("revision_after", sa.String(length=40), nullable=False, server_default="")
        )
        batch_op.add_column(
            sa.Column("diff_text", sa.Text(), nullable=False, server_default="")
        )
        batch_op.add_column(
            sa.Column("dry_run_result", sa.String(length=255), nullable=False, server_default="")
        )


def downgrade() -> None:
    with op.batch_alter_table("remediation_records") as batch_op:
        batch_op.drop_column("dry_run_result")
        batch_op.drop_column("diff_text")
        batch_op.drop_column("revision_after")
        batch_op.drop_column("revision_before")
    with op.batch_alter_table("recommendations") as batch_op:
        batch_op.drop_column("dry_run_message")
        batch_op.drop_column("dry_run_passed")
