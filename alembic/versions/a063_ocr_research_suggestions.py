"""Закрытые OCR-кандидаты в существующей исследовательской очереди."""
from alembic import op
import sqlalchemy as sa

revision = 'a063_ocr_suggestions'
down_revision = 'a062_archive_ocr_fragments'
branch_labels = None
depends_on = None

OLD_TYPES = "suggestion_type IN ('profile','event','relation','citation','assertion')"
NEW_TYPES = "suggestion_type IN ('profile','event','relation','citation','assertion','ocr_entity')"


def upgrade():
    with op.batch_alter_table('research_suggestions') as batch:
        batch.add_column(sa.Column('ocr_fragment_id',sa.Integer(),nullable=True))
        batch.create_foreign_key('fk_research_suggestions_ocr_fragment','archive_ocr_fragments',['ocr_fragment_id'],['id'],ondelete='RESTRICT')
        batch.drop_constraint('ck_research_suggestions_type',type_='check')
        batch.create_check_constraint('ck_research_suggestions_type',NEW_TYPES)
        batch.create_check_constraint('ck_research_suggestions_ocr_fragment',
            "(suggestion_type = 'ocr_entity' AND ocr_fragment_id IS NOT NULL) OR (suggestion_type <> 'ocr_entity' AND ocr_fragment_id IS NULL)")


def downgrade():
    if op.get_bind().execute(sa.text("SELECT 1 FROM research_suggestions WHERE suggestion_type='ocr_entity' LIMIT 1")).first():
        raise RuntimeError('Откат удалит закрытые исследовательские предложения OCR. Восстановите согласованную резервную копию.')
    with op.batch_alter_table('research_suggestions') as batch:
        batch.drop_constraint('ck_research_suggestions_ocr_fragment',type_='check')
        batch.drop_constraint('ck_research_suggestions_type',type_='check')
        batch.create_check_constraint('ck_research_suggestions_type',OLD_TYPES)
        batch.drop_constraint('fk_research_suggestions_ocr_fragment',type_='foreignkey')
        batch.drop_column('ocr_fragment_id')
