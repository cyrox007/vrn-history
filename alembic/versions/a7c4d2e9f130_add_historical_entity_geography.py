"""Add canonical geography for historical entities.

Revision ID: a7c4d2e9f130
Revises: f5b2c3d4e610
"""
from alembic import op
import sqlalchemy as sa


revision = "a7c4d2e9f130"
down_revision = "f5b2c3d4e610"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "historical_entity_geography",
        sa.Column(
            "entity_id",
            sa.Integer(),
            sa.ForeignKey("historical_entities.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("latitude", sa.Float(), nullable=False),
        sa.Column("longitude", sa.Float(), nullable=False),
        sa.Column("label", sa.String(length=255), nullable=True),
        sa.Column(
            "precision",
            sa.String(length=24),
            nullable=False,
            server_default="approximate",
        ),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint(
            "latitude >= -90 AND latitude <= 90",
            name="ck_historical_entity_geography_latitude",
        ),
        sa.CheckConstraint(
            "longitude >= -180 AND longitude <= 180",
            name="ck_historical_entity_geography_longitude",
        ),
        sa.CheckConstraint(
            "precision IN ('exact', 'approximate', 'settlement', 'region')",
            name="ck_historical_entity_geography_precision",
        ),
    )


def downgrade():
    op.drop_table("historical_entity_geography")
