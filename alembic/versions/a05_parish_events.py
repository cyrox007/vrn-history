"""Типы приходских свидетельств; прежние строки не изменяются."""
from alembic import op
from sqlalchemy import text

revision = "a05_parish_events"
down_revision = "a0703_archive_public_history"
branch_labels = None
depends_on = None

OLD = ('birth','death','ordination','appointment','service','founded','consecrated','closed','destroyed','restored','other')
NEW = ('parish_appointment','parish_service','parish_service_period','parish_transfer','parish_construction','parish_dedication','parish_affiliation','parish_school','parish_population','parish_photo')


def _constraint(types):
    with op.batch_alter_table('historical_events') as batch:
        batch.drop_constraint('ck_historical_events_type', type_='check')
        batch.create_check_constraint('ck_historical_events_type', 'event_type IN (' + ','.join(repr(kind) for kind in types) + ')')


def upgrade():
    _constraint(OLD + NEW)


def downgrade():
    # Не превращать исторические свидетельства в бесформенное «other».
    if op.get_bind().execute(text("SELECT 1 FROM historical_events WHERE event_type LIKE 'parish_%' LIMIT 1")).first():
        raise RuntimeError('Откат без потери приходских свидетельств невозможен. Восстановите согласованную резервную копию.')
    _constraint(OLD)
