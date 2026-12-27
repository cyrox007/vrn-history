"""A16: extend the existing thematic outbox with an independent channel."""
from alembic import op
import sqlalchemy as sa

revision = "a16_telegram_channel"
down_revision = "a15_article_audio"
branch_labels = None
depends_on = None

def upgrade():
    with op.batch_alter_table("thematic_email_preferences") as b:
        b.add_column(sa.Column("telegram_enabled", sa.Boolean(), nullable=False, server_default=sa.false()))
        b.add_column(sa.Column("telegram_enabled_at", sa.DateTime()))
        b.add_column(sa.Column("telegram_binding", sa.String(64)))
        b.add_column(sa.Column("telegram_challenge", sa.String(64)))
        b.add_column(sa.Column("telegram_challenge_expires", sa.DateTime()))
        b.add_column(sa.Column("telegram_cursor_at", sa.DateTime()))
        b.add_column(sa.Column("telegram_cursor_id", sa.Integer(), nullable=False, server_default="0"))
        b.add_column(sa.Column("telegram_checked_at", sa.DateTime()))
        b.create_unique_constraint("uq_thematic_telegram_binding", ["telegram_binding"])
        b.create_unique_constraint("uq_thematic_telegram_challenge", ["telegram_challenge"])
    with op.batch_alter_table("thematic_email_deliveries") as b:
        b.add_column(sa.Column("channel", sa.String(12), nullable=False, server_default="email"))
        b.drop_constraint("uq_thematic_email_owner_article", type_="unique")
        b.create_unique_constraint("uq_thematic_owner_article_channel", ["owner_id", "article_id", "channel"])
        b.create_check_constraint("ck_thematic_channel", "channel IN ('email','telegram')")
        b.create_index("ix_thematic_channel_pending", ["channel", "status", "id"])

def downgrade():
    db=op.get_bind()
    if db.execute(sa.text("SELECT 1 FROM thematic_email_deliveries WHERE channel='telegram' LIMIT 1")).first() or db.execute(sa.text("SELECT 1 FROM thematic_email_preferences WHERE telegram_enabled OR telegram_binding IS NOT NULL OR telegram_challenge IS NOT NULL OR telegram_enabled_at IS NOT NULL LIMIT 1")).first():
        raise RuntimeError("Откат удалит историю канала Telegram. Требуется отдельное решение.")
    with op.batch_alter_table("thematic_email_deliveries") as b:
        b.drop_index("ix_thematic_channel_pending")
        b.drop_constraint("ck_thematic_channel", type_="check")
        b.drop_constraint("uq_thematic_owner_article_channel", type_="unique")
        b.create_unique_constraint("uq_thematic_email_owner_article", ["owner_id","article_id"])
        b.drop_column("channel")
    with op.batch_alter_table("thematic_email_preferences") as b:
        b.drop_constraint("uq_thematic_telegram_challenge",type_="unique")
        b.drop_constraint("uq_thematic_telegram_binding",type_="unique")
        for col in ("telegram_enabled","telegram_enabled_at","telegram_binding","telegram_challenge","telegram_challenge_expires","telegram_cursor_at","telegram_cursor_id","telegram_checked_at"):
            b.drop_column(col)
