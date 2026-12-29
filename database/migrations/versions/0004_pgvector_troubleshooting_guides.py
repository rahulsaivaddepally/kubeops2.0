"""Add pgvector troubleshooting_guides table for FR-03 RAG retrieval.

Revision ID: 0004_pgvector_guides
Revises: 0003_sp05_audit_fields
Create Date: 2026-12-29
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0004_pgvector_guides"
down_revision: Union[str, None] = "0003_sp05_audit_fields"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute("CREATE EXTENSION IF NOT EXISTS vector")
        op.execute(
            """
            CREATE TABLE IF NOT EXISTS troubleshooting_guides (
                guide_id VARCHAR(120) PRIMARY KEY,
                title VARCHAR(255) NOT NULL,
                source_path VARCHAR(255) NOT NULL,
                content TEXT NOT NULL,
                embedding vector(384) NOT NULL
            )
            """
        )
    else:
        op.create_table(
            "troubleshooting_guides",
            sa.Column("guide_id", sa.String(length=120), primary_key=True),
            sa.Column("title", sa.String(length=255), nullable=False),
            sa.Column("source_path", sa.String(length=255), nullable=False),
            sa.Column("content", sa.Text(), nullable=False),
            sa.Column("embedding", sa.Text(), nullable=False),
        )


def downgrade() -> None:
    op.drop_table("troubleshooting_guides")
