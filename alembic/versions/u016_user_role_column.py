"""Явная роль аккаунта, отделённая от метаданных профиля."""

from alembic import op
import sqlalchemy as sa

revision = "u016_user_role_column"
down_revision = "a0703_archive_public_history"
branch_labels = None
depends_on = None

# Старые неверные значения остаются неавторитетными диагностическими данными.
# json_each / json_object_agg сохраняют вложенный JSON и точность чисел, не
# превращая произвольные метаданные профиля в JSONB или Python float.
_ITEMS = "json_each(CASE WHEN json_typeof(user_data) = 'object' THEN user_data ELSE '{}'::json END) WITH ORDINALITY AS item(key, value, position)"
_VALID = "(json_typeof(user_data->'role') = 'string' AND user_data->>'role' IN ('admin', 'editor'))"
_ARCHIVE = "_u016_legacy_role"


def _guard(condition, message):
    # Только наличие конфликта, без вывода пользовательских данных.
    if op.get_bind().scalar(sa.text(f"SELECT EXISTS (SELECT 1 FROM users WHERE {condition})")):
        raise RuntimeError(message)


def upgrade():
    # DDL и перенос атомарны. Согласованный простой обоих версий приложения
    # обязателен: старый код после переноса больше не может читать роль.
    op.add_column("users", sa.Column("role", sa.String(6), nullable=True))
    _guard(f"(SELECT count(*) FROM {_ITEMS} WHERE key = 'role') > 1 OR "
           f"(SELECT count(*) FROM {_ITEMS} WHERE key = '{_ARCHIVE}') > 1",
           "Неоднозначные ключи роли в старых метаданных; требуется ручная проверка")
    _guard(f"(SELECT count(*) FROM {_ITEMS} WHERE key = '{_ARCHIVE}') > 0 AND "
           f"NOT COALESCE({_VALID}, false)",
           "Конфликт сохранённых метаданных роли; требуется ручная проверка")
    op.execute(sa.text(f"""
        UPDATE users
        SET role = CASE WHEN {_VALID} THEN user_data->>'role' ELSE NULL END,
            user_data = (SELECT COALESCE(json_object_agg(
                    CASE WHEN key = 'role' THEN '{_ARCHIVE}' ELSE key END, value ORDER BY position), '{{}}'::json)
                FROM {_ITEMS}
                WHERE key <> 'role' OR NOT COALESCE({_VALID}, false))
        WHERE json_typeof(user_data) = 'object' AND user_data->'role' IS NOT NULL
    """))
    op.create_check_constraint("ck_users_role", "users", "role IS NULL OR role IN ('admin', 'editor')")


def downgrade():
    # Не допускаем потери метаданных или повторной выдачи доступа через
    # оставленный другим писателем JSON-ключ. Остановить оба приложения.
    _guard(f"(SELECT count(*) FROM {_ITEMS} WHERE key = 'role') > 0 OR "
           f"(SELECT count(*) FROM {_ITEMS} WHERE key = '{_ARCHIVE}') > 1",
           "Откат неоднозначной роли невозможен без ручной проверки метаданных")
    _guard("role IS NOT NULL AND user_data IS NOT NULL AND "
           "json_typeof(user_data) NOT IN ('object', 'null')",
           "Откат роли в повреждённый профиль невозможен без ручной проверки")
    _guard(f"role IS NULL AND json_typeof(user_data->'{_ARCHIVE}') = 'string' "
           f"AND user_data->>'{_ARCHIVE}' IN ('admin', 'editor')",
           "Откат архивной роли мог бы предоставить доступ; требуется ручная проверка")
    op.execute(sa.text(f"""
        UPDATE users
        SET user_data = (SELECT COALESCE(json_object_agg(key, value ORDER BY position), '{{}}'::json)
            FROM (
                SELECT CASE WHEN role IS NULL AND key = '{_ARCHIVE}' THEN 'role' ELSE key END AS key, value, position
                  FROM {_ITEMS}
                UNION ALL
                SELECT 'role', to_json(role), 0 WHERE role IS NOT NULL
            ) AS restored)
        WHERE role IS NOT NULL OR (json_typeof(user_data) = 'object'
                                   AND user_data->'{_ARCHIVE}' IS NOT NULL)
    """))
    op.drop_constraint("ck_users_role", "users", type_="check")
    op.drop_column("users", "role")
