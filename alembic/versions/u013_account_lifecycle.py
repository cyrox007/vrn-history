"""U01.3 — состояние аккаунта, смена временного пароля и версия сессии."""
from alembic import op
import sqlalchemy as sa

revision = "u013_account_lifecycle"
down_revision = "a025c69ref01"
branch_labels = None
depends_on = None


def upgrade():
    # Без переразметки пользователей или архива: существующие аккаунты,
    # пароли, роли, связи авторства и история остаются прежними.
    op.add_column("users", sa.Column("is_blocked", sa.Boolean(), nullable=False,
                                     server_default=sa.false()))
    op.add_column("users", sa.Column("must_change_password", sa.Boolean(), nullable=False,
                                     server_default=sa.false()))
    op.add_column("users", sa.Column("session_version", sa.BigInteger(), nullable=False,
                                     server_default="0"))


def downgrade():
    # Старый код не соблюдает состояние/отзыв. Не теряем эти данные
    # молча, если хотя бы один аккаунт уже использовал новый жизненный цикл.
    changed = op.get_bind().scalar(sa.text("SELECT count(*) FROM users WHERE "
        "is_blocked OR must_change_password OR session_version <> 0"))
    if changed:
        raise RuntimeError("Нужна согласованная резервная копия: откат потеряет состояние аккаунтов и отзыв сеансов")
    op.drop_column("users", "session_version")
    op.drop_column("users", "must_change_password")
    op.drop_column("users", "is_blocked")
