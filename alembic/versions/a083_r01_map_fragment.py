"""Optional reviewed rectangle of an unchanged historical map original."""
from alembic import op
import sqlalchemy as sa

revision = "a083_r01_map_fragment"
down_revision = "a18_archive_djvu"
branch_labels = None
depends_on = None

TABLE = "historical_map_calibrations"
FIELDS = ("crop_left", "crop_top", "crop_right", "crop_bottom")
CHECK = "(crop_left IS NULL AND crop_top IS NULL AND crop_right IS NULL AND crop_bottom IS NULL) OR (crop_left IS NOT NULL AND crop_top IS NOT NULL AND crop_right IS NOT NULL AND crop_bottom IS NOT NULL AND crop_left >= 0 AND crop_top >= 0 AND crop_right <= width AND crop_bottom <= height AND crop_right - crop_left >= 100 AND crop_bottom - crop_top >= 100)"

def upgrade():
    for key in FIELDS: op.add_column(TABLE, sa.Column(key, sa.Integer(), nullable=True))
    op.create_check_constraint("ck_map_calibration_crop", TABLE, CHECK)

def downgrade():
    if op.get_bind().execute(sa.text("SELECT 1 FROM historical_map_calibrations WHERE crop_left IS NOT NULL OR crop_top IS NOT NULL OR crop_right IS NOT NULL OR crop_bottom IS NOT NULL LIMIT 1")).first():
        raise RuntimeError("Откат удалит историю геопривязок фрагментов исторических карт.")
    op.drop_constraint("ck_map_calibration_crop", TABLE, type_="check")
    for key in FIELDS: op.drop_column(TABLE, key)
