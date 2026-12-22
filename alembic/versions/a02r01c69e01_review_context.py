"""А02.1-R01: версия редакторского состояния и связанная история выбора."""
from alembic import op
import sqlalchemy as sa

revision = "a02r01c69e01"
down_revision = "f2a02b1c69de"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("historical_assertion_groups",sa.Column("editor_version",sa.Integer(),nullable=False,server_default="1"))
    op.add_column("historical_assertion_decisions",sa.Column("transition_context",sa.JSON(),nullable=True))
    # Предыдущие решения могли изменить состояние группы до появления версии.
    # Консервативная начальная версия требует обновить старую открытую команду.
    op.execute(sa.text("UPDATE historical_assertion_groups AS g SET editor_version = 1 + "
        "(SELECT count(*) FROM historical_assertion_decisions d JOIN historical_assertions a "
        "ON a.id=d.assertion_id WHERE a.group_id=g.id)"))


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT count(*) FROM historical_assertion_decisions WHERE transition_context IS NOT NULL")):
        raise RuntimeError("Нельзя удалить связанную историю решений; восстановите согласованную резервную копию")
    op.drop_column("historical_assertion_decisions","transition_context")
    op.drop_column("historical_assertion_groups","editor_version")
