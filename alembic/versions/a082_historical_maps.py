"""Bind historical map witnesses to exact current public archive scans."""
from alembic import op
import sqlalchemy as sa

revision = "a082_historical_maps"
down_revision = "a081_historical_geography"
branch_labels = None
depends_on = None

TABLE = "historical_geography_observations"
OLD_KIND = "kind IN ('position','name','disappearance','affiliation','diocese_boundary','deanery_boundary')"
NEW_KIND = OLD_KIND[:-1]+",'historical_map')"
BINDING = "(kind = 'historical_map' AND map_page_revision IS NOT NULL AND map_page_revision > 0 AND map_page_sha256 IS NOT NULL AND length(map_page_sha256)=64) OR (kind <> 'historical_map' AND map_page_id IS NULL AND map_page_revision IS NULL AND map_page_sha256 IS NULL)"


def upgrade():
    with op.batch_alter_table(TABLE) as batch:
        batch.add_column(sa.Column("map_page_id",sa.Integer()))
        batch.add_column(sa.Column("map_page_revision",sa.Integer()))
        batch.add_column(sa.Column("map_page_sha256",sa.String(64)))
        batch.create_foreign_key("fk_geo_observation_archive_page","archive_pages",["map_page_id"],["id"],ondelete="SET NULL")
        batch.drop_constraint("ck_geo_observation_kind",type_="check")
        batch.create_check_constraint("ck_geo_observation_kind",NEW_KIND)
        batch.create_check_constraint("ck_geo_observation_map_binding",BINDING)


def downgrade():
    if op.get_bind().execute(sa.text("SELECT 1 FROM historical_geography_observations WHERE kind='historical_map' LIMIT 1")).first():
        raise RuntimeError("Откат удалит связь исторической карты с точным архивным оригиналом.")
    with op.batch_alter_table(TABLE) as batch:
        batch.drop_constraint("ck_geo_observation_map_binding",type_="check")
        batch.drop_constraint("ck_geo_observation_kind",type_="check")
        batch.create_check_constraint("ck_geo_observation_kind",OLD_KIND)
        batch.drop_constraint("fk_geo_observation_archive_page",type_="foreignkey")
        batch.drop_column("map_page_sha256");batch.drop_column("map_page_revision");batch.drop_column("map_page_id")
