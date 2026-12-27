"""Private uploaded narration, current published article binding, editorial review."""
from alembic import op
import sqlalchemy as sa

revision='a15_article_audio'
down_revision='a083_map_calibration'
branch_labels=None
depends_on=None


def upgrade():
    op.create_table('article_narrations',
        sa.Column('id',sa.Integer(),primary_key=True),
        sa.Column('article_id',sa.Integer(),sa.ForeignKey('articles.id',ondelete='CASCADE'),nullable=False),
        sa.Column('uploaded_by',sa.Integer(),sa.ForeignKey('users.id',ondelete='SET NULL')),
        sa.Column('reviewed_by',sa.Integer(),sa.ForeignKey('users.id',ondelete='SET NULL')),
        sa.Column('article_updated_at',sa.DateTime()),sa.Column('article_digest',sa.String(64),nullable=False),
        sa.Column('media_type',sa.String(24),nullable=False),sa.Column('byte_size',sa.Integer(),nullable=False),
        sa.Column('duration_ms',sa.Integer(),nullable=False),sa.Column('sha256',sa.String(64),nullable=False),
        sa.Column('audio_data',sa.LargeBinary()),sa.Column('state',sa.String(16),nullable=False,server_default='pending'),
        sa.Column('created_at',sa.DateTime(),nullable=False),sa.Column('reviewed_at',sa.DateTime()),sa.Column('retired_at',sa.DateTime()),
        sa.CheckConstraint("state IN ('pending','published','withdrawn','replaced','rejected')",name='ck_narration_state'),
        sa.CheckConstraint("media_type IN ('audio/wav','audio/mpeg')",name='ck_narration_mime'),
        sa.CheckConstraint("byte_size BETWEEN 1 AND 6291456 AND duration_ms BETWEEN 100 AND 1800000",name='ck_narration_bounds'),
        sa.CheckConstraint("length(sha256)=64 AND length(article_digest)=64",name='ck_narration_digest'),
        sa.CheckConstraint("((state IN ('pending','published') AND audio_data IS NOT NULL AND length(audio_data)=byte_size) OR (state IN ('withdrawn','replaced','rejected') AND audio_data IS NULL))",name='ck_narration_payload_state'),
        sa.CheckConstraint("state <> 'published' OR reviewed_at IS NOT NULL",name='ck_narration_review'),
    )
    op.create_index('ix_article_narrations_article_id','article_narrations',['article_id','id'])
    for state in ('pending','published'):
        op.create_index('uq_article_narrations_'+state,'article_narrations',['article_id'],unique=True,postgresql_where=sa.text(f"state='{state}'"),sqlite_where=sa.text(f"state='{state}'"))


def downgrade():
    # No invisible deletion of editorial recordings or their decision history.
    if op.get_bind().dialect.name=='postgresql':
        op.execute('LOCK TABLE article_narrations IN ACCESS EXCLUSIVE MODE')
    if op.get_bind().execute(sa.text('SELECT 1 FROM article_narrations LIMIT 1')).first():
        raise RuntimeError('Cannot downgrade while article narrations/history exist')
    op.drop_table('article_narrations')
