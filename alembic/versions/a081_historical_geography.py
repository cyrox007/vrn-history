"""Dated source-backed geographic observations; legacy map untouched."""
from alembic import op
import sqlalchemy as sa

revision = "a081_historical_geography"
down_revision = "a07_dictionary"
branch_labels = None
depends_on = None

def upgrade():
    op.create_table("historical_geography_observations",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("entity_id", sa.Integer(), sa.ForeignKey("historical_entities.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(24), nullable=False),
        sa.Column("label", sa.String(255), nullable=False),
        sa.Column("start_year", sa.Integer()), sa.Column("end_year", sa.Integer()),
        sa.Column("precision", sa.String(24), nullable=False),
        sa.Column("latitude", sa.Float()), sa.Column("longitude", sa.Float()), sa.Column("vertices", sa.JSON()),
        sa.Column("citation_id", sa.Integer(), sa.ForeignKey("article_citations.id", ondelete="SET NULL")),
        sa.Column("source_article_id", sa.Integer(), nullable=False), sa.Column("source_id", sa.Integer(), nullable=False),
        sa.Column("citation_token", sa.String(64), nullable=False), sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("reviewed_by", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("reviewed_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("kind IN ('position','name','disappearance','affiliation','diocese_boundary','deanery_boundary')", name="ck_geo_observation_kind"),
        sa.CheckConstraint("precision IN ('exact','approximate','settlement','region','unknown')", name="ck_geo_observation_precision"),
        sa.CheckConstraint("(start_year IS NULL AND end_year IS NULL) OR (start_year IS NOT NULL AND end_year IS NOT NULL AND start_year BETWEEN 1 AND 9999 AND end_year BETWEEN start_year AND 9999)", name="ck_geo_observation_years"),
        sa.CheckConstraint("(latitude IS NULL AND longitude IS NULL AND kind <> 'position') OR (kind = 'position' AND latitude IS NOT NULL AND longitude IS NOT NULL AND latitude BETWEEN -90 AND 90 AND longitude BETWEEN -180 AND 180)", name="ck_geo_observation_point"),
        sa.CheckConstraint("version > 0", name="ck_geo_observation_version"),
        sa.UniqueConstraint("fingerprint", name="uq_geo_observation_fingerprint"))
    op.create_index("ix_geo_observation_entity_year","historical_geography_observations",["entity_id","start_year","end_year","id"])

def downgrade():
    if op.get_bind().execute(sa.text("SELECT 1 FROM historical_geography_observations LIMIT 1")).first():
        raise RuntimeError("Откат удалит исторические географические свидетельства. Нужна согласованная резервная копия.")
    op.drop_table("historical_geography_observations")
