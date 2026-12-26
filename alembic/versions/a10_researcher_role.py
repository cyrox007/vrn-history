"""Explicit researcher account role, without editorial authority."""

from alembic import op
import sqlalchemy as sa

revision = "a10_researcher_role"
down_revision = "a10_research_workspace"
branch_labels = None
depends_on = None

OLD = "role IS NULL OR role IN ('admin', 'editor')"
NEW = "role IS NULL OR role IN ('admin', 'editor', 'researcher')"


def upgrade():
    op.drop_constraint("ck_users_role", "users", type_="check")
    op.alter_column("users", "role", existing_type=sa.String(6), type_=sa.String(10),
                    existing_nullable=True)
    op.create_check_constraint("ck_users_role", "users", NEW)


def downgrade():
    # Нельзя молча повысить исследователя до редактора или отобрать доступ.
    # DDL и проверка выполняются в одной транзакции PostgreSQL.
    # Блокируем конкурирующее создание/назначение роли до проверки.
    op.execute(sa.text("LOCK TABLE users IN ACCESS EXCLUSIVE MODE"))
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT 1 FROM users WHERE role='researcher')")):
        raise RuntimeError("Откат роли исследователя требует явного решения владельца об аккаунтах.")
    op.drop_constraint("ck_users_role", "users", type_="check")
    op.alter_column("users", "role", existing_type=sa.String(10), type_=sa.String(6),
                    existing_nullable=True)
    op.create_check_constraint("ck_users_role", "users", OLD)
