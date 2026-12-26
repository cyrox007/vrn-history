"""Private researcher workspace and submitted corrections in the scientific queue."""
from alembic import op
import sqlalchemy as sa

revision = 'a10_research_workspace'
down_revision = 'a082_r01_live_maps'
branch_labels = None
depends_on = None
OLD = "suggestion_type IN ('profile','event','relation','citation','assertion','ocr_entity')"
NEW = "suggestion_type IN ('profile','event','relation','citation','assertion','ocr_entity','correction')"


def upgrade():
    op.create_table('research_collections', sa.Column('id',sa.Integer(),primary_key=True),
        sa.Column('owner_id',sa.Integer(),sa.ForeignKey('users.id',ondelete='CASCADE'),nullable=False),
        sa.Column('name',sa.String(120),nullable=False),sa.Column('version',sa.Integer(),nullable=False),
        sa.UniqueConstraint('id','owner_id',name='uq_research_collection_owner'),
        sa.UniqueConstraint('owner_id','name',name='uq_research_collection_name'))
    op.create_table('research_workspace_items',sa.Column('id',sa.Integer(),primary_key=True),
        sa.Column('owner_id',sa.Integer(),sa.ForeignKey('users.id',ondelete='CASCADE'),nullable=False),
        sa.Column('collection_id',sa.Integer()),sa.Column('kind',sa.String(16),nullable=False),
        sa.Column('target_kind',sa.String(12)),sa.Column('target_id',sa.Integer()),
        sa.Column('title',sa.String(160),nullable=False),sa.Column('text',sa.Text(),nullable=False),
        sa.Column('filters',sa.JSON()),sa.Column('version',sa.Integer(),nullable=False),sa.Column('created_at',sa.DateTime(),nullable=False),
        sa.ForeignKeyConstraint(['collection_id','owner_id'],['research_collections.id','research_collections.owner_id'],name='fk_research_item_collection_owner',ondelete='CASCADE'),
        sa.CheckConstraint("kind IN ('favorite','note','query','bibliography','subscription')",name='ck_research_item_kind'),
        sa.CheckConstraint("(target_kind IS NULL AND target_id IS NULL) OR (target_kind IS NOT NULL AND target_id IS NOT NULL AND target_kind IN ('article','entity','source') AND target_id > 0)",name='ck_research_item_target'))
    op.create_index('ix_research_item_owner_kind','research_workspace_items',['owner_id','kind','id'])
    op.create_index('ix_research_item_collection','research_workspace_items',['collection_id','owner_id'])
    with op.batch_alter_table('research_suggestions') as batch:
        batch.add_column(sa.Column('submitted_by',sa.Integer()))
        batch.create_foreign_key('fk_research_suggestions_submitter','users',['submitted_by'],['id'],ondelete='SET NULL')
        batch.drop_constraint('ck_research_suggestions_type',type_='check')
        batch.create_check_constraint('ck_research_suggestions_type',NEW)
        batch.create_index('ix_research_suggestions_submitter',['submitted_by','id'])


def downgrade():
    db=op.get_bind()
    for table in ('research_collections','research_workspace_items'):
        if db.execute(sa.text(f'SELECT 1 FROM {table} LIMIT 1')).first():
            raise RuntimeError('Откат удалит личные материалы исследователей.')
    if db.execute(sa.text("SELECT 1 FROM research_suggestions WHERE suggestion_type='correction' LIMIT 1")).first():
        raise RuntimeError('Откат удалит предложения исследователей.')
    with op.batch_alter_table('research_suggestions') as batch:
        batch.drop_index('ix_research_suggestions_submitter')
        batch.drop_constraint('ck_research_suggestions_type',type_='check')
        batch.create_check_constraint('ck_research_suggestions_type',OLD)
        batch.drop_constraint('fk_research_suggestions_submitter',type_='foreignkey')
        batch.drop_column('submitted_by')
    op.drop_table('research_workspace_items')
    op.drop_table('research_collections')
