"""Редактируемые ссылки социальных сетей проекта."""
from alembic import op
import sqlalchemy as sa

revision = "a19_social_links"
down_revision = "a083_r01_map_fragment"
branch_labels = None
depends_on = None

_DEFAULTS = ("https://t.me/genealogiya_i_cerkov_tg", "https://vk.com/public217193021")


def upgrade():
    table = op.create_table(
        "social_links",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("telegram_url", sa.String(256), nullable=False),
        sa.Column("vk_url", sa.String(256), nullable=False),
        sa.CheckConstraint("id = 1", name="ck_social_links_singleton"),
    )
    op.bulk_insert(table, [{"id": 1, "telegram_url": _DEFAULTS[0], "vk_url": _DEFAULTS[1]}])


def downgrade():
    row = op.get_bind().execute(sa.text(
        "SELECT telegram_url, vk_url FROM social_links WHERE id = 1")).one_or_none()
    if row is None or tuple(row) != _DEFAULTS:
        raise RuntimeError("Откат утратит изменённые ссылки социальных сетей; сохраните настройки")
    op.drop_table("social_links")
