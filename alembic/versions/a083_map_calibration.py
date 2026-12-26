"""Explicit, versioned north-up map calibration; no automatic backfill."""
from alembic import op
import sqlalchemy as sa

revision = "a083_map_calibration"
down_revision = "a065_a10_a12_merge"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("historical_map_calibrations",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("observation_id", sa.Integer(), sa.ForeignKey("historical_geography_observations.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("observation_version", sa.Integer(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("width", sa.Integer(), nullable=False), sa.Column("height", sa.Integer(), nullable=False),
        sa.Column("controls", sa.JSON(), nullable=False), sa.Column("basis", sa.Text(), nullable=False),
        sa.Column("south", sa.Float(), nullable=False), sa.Column("west", sa.Float(), nullable=False),
        sa.Column("north", sa.Float(), nullable=False), sa.Column("east", sa.Float(), nullable=False),
        sa.Column("uncertainty_m", sa.Float(), nullable=False), sa.Column("residual_m", sa.Float(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("reviewed_by", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("reviewed_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("observation_id", "observation_version", "version", name="uq_map_calibration_revision"),
        sa.CheckConstraint("observation_version > 0 AND version > 0", name="ck_map_calibration_versions"),
        sa.CheckConstraint("width >= 100 AND height >= 100 AND width * height <= 20000000", name="ck_map_calibration_dimensions"),
        sa.CheckConstraint("south >= -85.05112878 AND north <= 85.05112878 AND south < north AND west >= -180 AND east <= 180 AND west < east", name="ck_map_calibration_bounds"),
        sa.CheckConstraint("uncertainty_m >= 1 AND uncertainty_m <= 5000 AND residual_m >= 0 AND residual_m <= uncertainty_m", name="ck_map_calibration_uncertainty"))


def downgrade():
    if op.get_bind().execute(sa.text("SELECT 1 FROM historical_map_calibrations LIMIT 1")).first():
        raise RuntimeError("Откат удалит историю подтверждённых геопривязок исторических карт.")
    op.drop_table("historical_map_calibrations")
