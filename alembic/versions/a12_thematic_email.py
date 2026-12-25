"""A12 opt-in and durable thematic delivery intentions; no automatic sending."""
from alembic import op
import sqlalchemy as sa
revision='a12_thematic_email'
down_revision='a10_research_workspace'
branch_labels=None
depends_on=None


def upgrade():
    op.create_table('thematic_email_preferences',sa.Column('owner_id',sa.Integer(),sa.ForeignKey('users.id',ondelete='CASCADE'),primary_key=True),
        sa.Column('enabled',sa.Boolean(),nullable=False,server_default=sa.false()),sa.Column('enabled_at',sa.DateTime()),
        sa.Column('email_binding',sa.String(64)),sa.Column('cursor_at',sa.DateTime()),sa.Column('cursor_id',sa.Integer(),nullable=False),sa.Column('checked_at',sa.DateTime()))
    op.create_table('thematic_email_deliveries',sa.Column('id',sa.Integer(),primary_key=True),
        sa.Column('owner_id',sa.Integer(),sa.ForeignKey('users.id',ondelete='CASCADE'),nullable=False),
        sa.Column('article_id',sa.Integer(),sa.ForeignKey('articles.id',ondelete='CASCADE'),nullable=False),
        sa.Column('status',sa.String(16),nullable=False),sa.Column('created_at',sa.DateTime(),nullable=False),
        sa.Column('claimed_at',sa.DateTime()),sa.Column('finished_at',sa.DateTime()),
        sa.UniqueConstraint('owner_id','article_id',name='uq_thematic_email_owner_article'),
        sa.CheckConstraint("status IN ('pending','sending','sent','suppressed','uncertain')",name='ck_thematic_email_status'))
    op.create_index('ix_thematic_email_pending','thematic_email_deliveries',['status','id'])
    op.create_index('ix_thematic_email_owner','thematic_email_deliveries',['owner_id','id'])


def downgrade():
    for table in ('thematic_email_deliveries','thematic_email_preferences'):
        if op.get_bind().execute(sa.text(f'SELECT 1 FROM {table} LIMIT 1')).first():
            raise RuntimeError('Откат удалит согласия или журнал доставки уведомлений.')
    op.drop_table('thematic_email_deliveries');op.drop_table('thematic_email_preferences')
