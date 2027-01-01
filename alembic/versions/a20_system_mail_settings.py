"""Общая SMTP-конфигурация без хранения учётных данных."""
from alembic import op
import sqlalchemy as sa

revision = 'a20_system_mail_settings'
down_revision = 'a19_social_links'
branch_labels = None
depends_on = None


def upgrade():
    table = op.create_table(
        'system_mail_settings',
        sa.Column('id', sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column('revision', sa.Integer(), nullable=False),
        sa.Column('enabled', sa.Boolean(), nullable=False),
        sa.Column('host', sa.String(253), nullable=False),
        sa.Column('port', sa.Integer(), nullable=False),
        sa.Column('security', sa.String(8), nullable=False),
        sa.Column('sender', sa.String(254), nullable=False),
        sa.Column('last_test_at', sa.DateTime(timezone=False), nullable=True),
        sa.CheckConstraint('id = 1', name='ck_system_mail_singleton'),
        sa.CheckConstraint('revision >= 0', name='ck_system_mail_revision'),
        sa.CheckConstraint("(security = 'ssl' AND port = 465) OR (security = 'starttls' AND port = 587)",
                           name='ck_system_mail_tls_port'),
    )
    op.bulk_insert(table, [{'id': 1, 'revision': 0, 'enabled': False, 'host': '',
                           'port': 465, 'security': 'ssl', 'sender': ''}])


def downgrade():
    row = op.get_bind().execute(sa.text('SELECT revision, enabled, host, port, security, sender, last_test_at FROM system_mail_settings WHERE id = 1')).one_or_none()
    if row is None or tuple(row) != (0, False, '', 465, 'ssl', '', None):
        raise RuntimeError('Откат утратит системную конфигурацию почты; сохраните настройки и отключите старый пилот')
    op.drop_table('system_mail_settings')
