"""Editorial dictionary without rewriting articles or existing evidence."""
from alembic import op
import sqlalchemy as sa

revision = 'a07_dictionary'
down_revision = 'a063_ocr_suggestions'
branch_labels = None
depends_on = None


def upgrade():
    # Declare the schema explicitly; no runtime metadata create_all for existing tables.
    op.create_table('dictionary_entries',
        sa.Column('id',sa.Integer(),primary_key=True),sa.Column('term',sa.String(160),nullable=False),
        sa.Column('kind',sa.String(24),nullable=False),sa.Column('definition',sa.String(600),nullable=False),
        sa.Column('citation_id',sa.Integer(),sa.ForeignKey('article_citations.id',ondelete='SET NULL')),
        sa.Column('source_article_id',sa.Integer(),nullable=False),sa.Column('source_id',sa.Integer(),nullable=False),
        sa.Column('citation_key',sa.String(36),nullable=False),sa.Column('source_fingerprint',sa.String(64),nullable=False),
        sa.Column('source_pages',sa.String(80)),sa.Column('fingerprint',sa.String(64),nullable=False),
        sa.Column('active',sa.Boolean(),nullable=False,server_default=sa.false()),
        sa.Column('version',sa.Integer(),nullable=False,server_default='1'),
        sa.Column('reviewed_by',sa.Integer(),sa.ForeignKey('users.id',ondelete='SET NULL')),
        sa.Column('reviewed_at',sa.DateTime(),nullable=False),
        sa.CheckConstraint("kind IN ('term','position','institution','unit','document')",name='ck_dictionary_entry_kind'),
        sa.CheckConstraint('version > 0',name='ck_dictionary_entry_version'),
        sa.UniqueConstraint('fingerprint',name='uq_dictionary_entry_fingerprint'))
    op.create_index('ix_dictionary_entry_term','dictionary_entries',['term','id'])
    op.create_table('dictionary_links',
        sa.Column('id',sa.Integer(),primary_key=True),sa.Column('article_id',sa.Integer(),sa.ForeignKey('articles.id',ondelete='CASCADE'),nullable=False),
        sa.Column('entry_id',sa.Integer(),sa.ForeignKey('dictionary_entries.id',ondelete='RESTRICT'),nullable=False),
        sa.Column('entry_version',sa.Integer(),nullable=False),sa.Column('surface',sa.String(160),nullable=False),
        sa.Column('locator_key',sa.String(64),nullable=False),sa.Column('active',sa.Boolean(),nullable=False,server_default=sa.false()),
        sa.Column('version',sa.Integer(),nullable=False,server_default='1'),
        sa.Column('reviewed_by',sa.Integer(),sa.ForeignKey('users.id',ondelete='SET NULL')),
        sa.Column('reviewed_at',sa.DateTime(),nullable=False),
        sa.CheckConstraint('version > 0 AND entry_version > 0',name='ck_dictionary_link_version'),
        sa.UniqueConstraint('article_id','surface','locator_key',name='uq_dictionary_link_occurrence'))
    op.create_index('ix_dictionary_links_article','dictionary_links',['article_id','id'])


def downgrade():
    if op.get_bind().execute(sa.text('SELECT 1 FROM dictionary_entries LIMIT 1')).first():
        raise RuntimeError('Откат удалит редакторские словарные карточки. Восстановите согласованную резервную копию.')
    op.drop_table('dictionary_links')
    op.drop_table('dictionary_entries')
