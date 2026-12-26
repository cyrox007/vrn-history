"""Явный профиль OCR и проверяемое происхождение машинного результата."""
from alembic import op
import sqlalchemy as sa

revision = 'a065_ocr_profiles'
down_revision = 'a082_r01_live_maps'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('archive_ocr', sa.Column('ocr_profile', sa.String(24), nullable=True))
    op.add_column('archive_ocr', sa.Column('model_provenance', sa.JSON(), nullable=True))


def downgrade():
    if op.get_bind().execute(sa.text(
            'SELECT 1 FROM archive_ocr WHERE ocr_profile IS NOT NULL OR model_provenance IS NOT NULL LIMIT 1')).first():
        raise RuntimeError('Откат утратит профиль или происхождение OCR. Восстановите согласованную резервную копию.')
    op.drop_column('archive_ocr', 'model_provenance')
    op.drop_column('archive_ocr', 'ocr_profile')
