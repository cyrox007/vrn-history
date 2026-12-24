"""Закрытая версия OCR; сканы и опубликованные материалы не меняются."""
from alembic import op
import sqlalchemy as sa

revision = 'a061_archive_ocr'
down_revision = 'a05_parish_events'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('archive_ocr',
        sa.Column('page_id', sa.Integer(), sa.ForeignKey('archive_pages.id', ondelete='RESTRICT'), primary_key=True),
        sa.Column('revision', sa.Integer(), primary_key=True),
        sa.Column('scan_sha256', sa.String(64), nullable=False),
        sa.Column('status', sa.String(20), nullable=False),
        sa.Column('attempts', sa.Integer(), nullable=False),
        sa.Column('lease_token', sa.String(32)), sa.Column('lease_until', sa.DateTime()),
        sa.Column('error_code', sa.String(40)), sa.Column('engine', sa.String(80)),
        sa.Column('raw_text', sa.Text()), sa.Column('reviewed_text', sa.Text()), sa.Column('normalized_text', sa.Text()),
        sa.Column('created_at', sa.DateTime(), nullable=False), sa.Column('reviewed_at', sa.DateTime()),
        sa.Column('reviewed_by', sa.Integer(), sa.ForeignKey('users.id', ondelete='SET NULL')),
        sa.CheckConstraint('revision > 0 AND attempts >= 0', name='ck_archive_ocr_version'),
        sa.CheckConstraint("status IN ('queued','running','recognized','reviewed','failed','obsolete')", name='ck_archive_ocr_status'))
    op.create_index('ix_archive_ocr_queue', 'archive_ocr', ['status','lease_until','created_at'])


def downgrade():
    if op.get_bind().execute(sa.text('SELECT 1 FROM archive_ocr LIMIT 1')).first():
        raise RuntimeError('Откат удалит сохранённые результаты OCR. Восстановите согласованную резервную копию.')
    op.drop_index('ix_archive_ocr_queue', table_name='archive_ocr')
    op.drop_table('archive_ocr')
