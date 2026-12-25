"""Монотонная версия OCR-очереди для ручной проверки после ошибки."""
from alembic import op
import sqlalchemy as sa

revision = 'a064_ocr_manual_transcription'
down_revision = 'a063_ocr_suggestions'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('archive_ocr') as batch:
        batch.add_column(sa.Column('queue_generation', sa.Integer(), nullable=False, server_default='1'))
        batch.create_check_constraint('ck_archive_ocr_queue_generation', 'queue_generation > 0')


def downgrade():
    # Earlier versions did not distinguish a manual result from an engine result.
    # Do not silently downgrade an already reviewed manual transcription.
    if op.get_bind().execute(sa.text(
            "SELECT 1 FROM archive_ocr WHERE status='reviewed' AND engine IS NULL "
            "AND error_code IN ('engine_failed','lease_expired') LIMIT 1")).first():
        raise RuntimeError('Откат не поддерживает происхождение ручных транскрипций OCR. Восстановите согласованную резервную копию.')
    with op.batch_alter_table('archive_ocr') as batch:
        batch.drop_constraint('ck_archive_ocr_queue_generation', type_='check')
        batch.drop_column('queue_generation')
