"""История подтверждений и точные фрагменты OCR; прежний текст неизменяем."""
from alembic import op
import sqlalchemy as sa

revision = 'a062_archive_ocr_fragments'
down_revision = 'a061_archive_ocr'
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    if bind.execute(sa.text("SELECT 1 FROM archive_ocr WHERE status='reviewed' AND (reviewed_text IS NULL OR reviewed_at IS NULL) LIMIT 1")).first():
        raise RuntimeError('Неполный подтверждённый результат OCR. Проверьте согласованную резервную копию.')
    with op.batch_alter_table('archive_ocr') as batch:
        batch.add_column(sa.Column('review_version', sa.Integer(), nullable=False, server_default='0'))
        batch.create_check_constraint('ck_archive_ocr_review_version', 'review_version >= 0')
    op.create_table('archive_ocr_reviews',
        sa.Column('page_id', sa.Integer(), primary_key=True), sa.Column('revision', sa.Integer(), primary_key=True),
        sa.Column('review_version', sa.Integer(), primary_key=True), sa.Column('text', sa.Text(), nullable=False),
        sa.Column('reason', sa.String(255), nullable=False), sa.Column('reviewed_at', sa.DateTime(), nullable=False),
        sa.Column('reviewed_by', sa.Integer(), sa.ForeignKey('users.id', ondelete='SET NULL')),
        sa.Column('reviewer_name', sa.String(255)),
        sa.ForeignKeyConstraint(['page_id','revision'], ['archive_ocr.page_id','archive_ocr.revision'], ondelete='RESTRICT'),
        sa.CheckConstraint('review_version > 0', name='ck_archive_ocr_reviews_version'))
    bind.execute(sa.text("""INSERT INTO archive_ocr_reviews (page_id, revision, review_version, text, reason, reviewed_at, reviewed_by, reviewer_name)
        SELECT o.page_id, o.revision, 1, o.reviewed_text, :reason, o.reviewed_at, o.reviewed_by, NULL
        FROM archive_ocr o WHERE o.status='reviewed'"""),
        {'reason':'Перенос первичного подтверждения A06.1'})
    bind.execute(sa.text("UPDATE archive_ocr SET review_version=1 WHERE status='reviewed'"))
    op.create_table('archive_ocr_fragments',
        sa.Column('id', sa.Integer(), primary_key=True), sa.Column('page_id', sa.Integer(), nullable=False),
        sa.Column('revision', sa.Integer(), nullable=False), sa.Column('review_version', sa.Integer(), nullable=False),
        sa.Column('x', sa.Integer(), nullable=False), sa.Column('y', sa.Integer(), nullable=False),
        sa.Column('width', sa.Integer(), nullable=False), sa.Column('height', sa.Integer(), nullable=False),
        sa.Column('text_start', sa.Integer(), nullable=False), sa.Column('text_end', sa.Integer(), nullable=False),
        sa.Column('quote', sa.Text(), nullable=False), sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('created_by', sa.Integer(), sa.ForeignKey('users.id', ondelete='SET NULL')),
        sa.ForeignKeyConstraint(['page_id','revision','review_version'], ['archive_ocr_reviews.page_id','archive_ocr_reviews.revision','archive_ocr_reviews.review_version'], ondelete='RESTRICT'),
        sa.CheckConstraint('x >= 0 AND y >= 0 AND width > 0 AND height > 0', name='ck_archive_ocr_fragments_box'),
        sa.CheckConstraint('text_start >= 0 AND text_end > text_start', name='ck_archive_ocr_fragments_range'),
        sa.UniqueConstraint('page_id','revision','review_version','x','y','width','height','text_start','text_end', name='uq_archive_ocr_fragments_exact'))
    op.create_index('ix_archive_ocr_fragments_review', 'archive_ocr_fragments', ['page_id','revision','review_version','id'])


def downgrade():
    bind = op.get_bind()
    if bind.execute(sa.text('SELECT 1 FROM archive_ocr_reviews LIMIT 1')).first():
        raise RuntimeError('Откат удалит историю проверки OCR. Восстановите согласованную резервную копию.')
    op.drop_index('ix_archive_ocr_fragments_review', table_name='archive_ocr_fragments')
    op.drop_table('archive_ocr_fragments')
    op.drop_table('archive_ocr_reviews')
    with op.batch_alter_table('archive_ocr') as batch:
        batch.drop_constraint('ck_archive_ocr_review_version', type_='check')
        batch.drop_column('review_version')
