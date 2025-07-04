"""Increase password_hash length

Revision ID: 9dca0f09f72d
Revises: 227eb4afcac8
Create Date: 2025-07-04 14:46:42.472356

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '9dca0f09f72d'
down_revision: Union[str, Sequence[str], None] = '227eb4afcac8'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade():
    # Изменяем тип с VARCHAR(50) на TEXT или VARCHAR(255)
    with op.batch_alter_table('user') as batch_op:
        batch_op.alter_column(
            'hash_password',
            type_=sa.String(255), # если хочешь ограничить
            existing_type=sa.String(length=50),
            nullable=False
        )

def downgrade():
    with op.batch_alter_table('user') as batch_op:
        batch_op.alter_column(
            'hash_password',
            type_=sa.String(length=50),
            existing_type=sa.Text(),
            nullable=False
        )
