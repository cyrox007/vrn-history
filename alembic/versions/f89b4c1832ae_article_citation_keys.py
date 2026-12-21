"""Stable article citation keys.

Revision ID: f89b4c1832ae
Revises: a7c4d2e9f130
"""
from uuid import uuid4

import sqlalchemy as sa
from alembic import op


revision = "f89b4c1832ae"
down_revision = "a7c4d2e9f130"
branch_labels = None
depends_on = None
CONSTRAINT = "uq_article_citation_key"


def upgrade():
    op.add_column("article_citations", sa.Column("citation_key", sa.String(36)))
    table = sa.table("article_citations", sa.column("id", sa.Integer),
                     sa.column("citation_key", sa.String(36)))
    db = op.get_bind()
    while rows := db.execute(
        sa.select(table.c.id).where(table.c.citation_key.is_(None))
        .order_by(table.c.id).limit(500)
    ).scalars().all():
        db.execute(
            table.update().where(table.c.id == sa.bindparam("row_id"))
            .values(citation_key=sa.bindparam("value")),
            [{"row_id": row, "value": str(uuid4())} for row in rows],
        )
    with op.batch_alter_table("article_citations") as batch:
        batch.alter_column("citation_key", existing_type=sa.String(36), nullable=False)
        batch.create_unique_constraint(CONSTRAINT, ["article_id", "citation_key"])


def downgrade():
    with op.batch_alter_table("article_citations") as batch:
        batch.drop_constraint(CONSTRAINT, type_="unique")
        batch.drop_column("citation_key")
