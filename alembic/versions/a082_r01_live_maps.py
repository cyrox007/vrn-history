"""Preserve exact previously confirmed historical-map locators; cap live scans."""
import re
from alembic import op
import sqlalchemy as sa

revision="a082_r01_live_maps"
down_revision=("a082_historical_maps","a081_r01_live_binding")
branch_labels=None
depends_on=None

TABLE="historical_geography_observations"
PAGE_RANGE=re.compile(r"[0-9]+(?:\s*[-–—]\s*[0-9]+)?(?:\s*,\s*[0-9]+(?:\s*[-–—]\s*[0-9]+)?)*")


def _locator(value):
    text=" ".join(str(value).split()) if value is not None else ""
    return f"С. {text}" if PAGE_RANGE.fullmatch(text) else text


def upgrade():
    op.add_column(TABLE,sa.Column("map_page_locator",sa.String(96)))
    conn=op.get_bind();meta=sa.MetaData();obs=sa.Table(TABLE,meta,autoload_with=conn)
    page=sa.Table("archive_pages",meta,autoload_with=conn)
    c=sa.Table("article_citations",meta,autoload_with=conn);a=sa.Table("articles",meta,autoload_with=conn)
    source=sa.Table("research_sources",meta,autoload_with=conn)
    after=0
    while True:
        rows=conn.execute(sa.select(obs.c.id,obs.c.source_pages,page.c.locator)
            .select_from(obs.join(page,page.c.id==obs.c.map_page_id).join(c,c.c.id==obs.c.citation_id)
                         .join(a,a.c.id==c.c.article_id).join(source,source.c.id==c.c.source_id))
            .where(obs.c.id>after,obs.c.kind=="historical_map",obs.c.citation_key.is_not(None),
                obs.c.source_title.is_not(None),a.c.status=="published",obs.c.source_article_id==a.c.id,
                obs.c.source_id==source.c.id,obs.c.citation_key==c.c.citation_key,
                obs.c.source_pages.is_not_distinct_from(c.c.pages),obs.c.source_quote.is_not_distinct_from(c.c.quote),
                obs.c.source_note.is_not_distinct_from(c.c.note),obs.c.source_title==source.c.title,
                obs.c.source_fingerprint==source.c.fingerprint,
                page.c.is_public.is_(True),page.c.source_id==obs.c.source_id,
                page.c.revision==obs.c.map_page_revision,page.c.sha256==obs.c.map_page_sha256)
            .order_by(obs.c.id).limit(200)).all()
        if not rows:break
        for row in rows:
            if _locator(row.source_pages)==row.locator:
                conn.execute(obs.update().where(obs.c.id==row.id).values(map_page_locator=row.locator))
        after=rows[-1].id


def downgrade():
    if op.get_bind().execute(sa.text("SELECT 1 FROM historical_geography_observations WHERE kind='historical_map' LIMIT 1")).first():
        raise RuntimeError("Откат отменит exact-проверку локатора исторических карт.")
    op.drop_column(TABLE,"map_page_locator")
