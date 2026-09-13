"""Add persistent authenticated-user activity journal.

Revision ID: a6f4c8d9e210
Revises: f4b9c2d7a103
"""
from alembic import op
import sqlalchemy as sa

revision = "a6f4c8d9e210"
down_revision = "f4b9c2d7a103"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "user_activity",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=True),
        sa.Column("username", sa.String(length=80), nullable=False),
        sa.Column("action", sa.String(length=80), nullable=False),
        sa.Column("entity_type", sa.String(length=50), nullable=True),
        sa.Column("entity_id", sa.Integer(), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("changes", sa.JSON(), nullable=False),
        sa.Column("ip_address", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_user_activity_created_at", "user_activity", ["created_at", "id"])
    op.create_index("ix_user_activity_user_created", "user_activity", ["user_id", "created_at", "id"])
    op.create_index("ix_user_activity_action_created", "user_activity", ["action", "created_at", "id"])


def downgrade():
    op.drop_index("ix_user_activity_action_created", table_name="user_activity")
    op.drop_index("ix_user_activity_user_created", table_name="user_activity")
    op.drop_index("ix_user_activity_created_at", table_name="user_activity")
    op.drop_table("user_activity")
