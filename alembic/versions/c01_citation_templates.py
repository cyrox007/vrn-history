"""Version the public article citation template."""

from alembic import op
import sqlalchemy as sa


revision = "c01_citation_templates"
down_revision = "a025c69ref01"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "citation_template_versions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("pattern", sa.Text()),
        sa.Column("author", sa.String(50), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("restored_from", sa.Integer()),
    )


def downgrade():
    op.drop_table("citation_template_versions")
