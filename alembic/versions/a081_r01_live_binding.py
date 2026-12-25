"""A08 R01: recover only exact previously confirmed citation snapshots."""
from hashlib import sha256
import json
from alembic import op
import sqlalchemy as sa

revision="a081_r01_live_binding"
down_revision=("a081_historical_geography","a07_r01_citation_binding")
branch_labels=None
depends_on=None

TABLE="historical_geography_observations"
BATCH=200


def _token(row):
    # Historical A08.1 token format; keep it frozen here for repeatable migrations.
    value=[row.citation_id,row.article_id,row.citation_key,row.pages,row.quote,row.note,
           row.source_id,row.fingerprint,row.title]
    return sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(",",":")).encode()).hexdigest()


def upgrade():
    for name,kind in (("citation_key",sa.String(36)),("source_pages",sa.String(80)),("source_quote",sa.Text()),
                      ("source_note",sa.Text()),("source_fingerprint",sa.String(64)),("source_title",sa.String(255))):
        op.add_column(TABLE,sa.Column(name,kind))
    conn=op.get_bind();meta=sa.MetaData()
    obs=sa.Table(TABLE,meta,autoload_with=conn)
    c=sa.Table("article_citations",meta,autoload_with=conn);a=sa.Table("articles",meta,autoload_with=conn)
    s=sa.Table("research_sources",meta,autoload_with=conn)
    after=0
    while True:
        rows=conn.execute(sa.select(obs.c.id,obs.c.citation_token,obs.c.citation_id,
            c.c.article_id,c.c.citation_key,c.c.pages,c.c.quote,c.c.note,c.c.source_id,s.c.fingerprint,s.c.title)
            .select_from(obs.join(c,c.c.id==obs.c.citation_id).join(a,a.c.id==c.c.article_id).join(s,s.c.id==c.c.source_id))
            .where(obs.c.id>after,obs.c.source_article_id==a.c.id,obs.c.source_id==s.c.id,a.c.status=="published")
            .order_by(obs.c.id).limit(BATCH)).all()
        if not rows:break
        for row in rows:
            if row.citation_token==_token(row):
                conn.execute(obs.update().where(obs.c.id==row.id).values(citation_key=row.citation_key,
                    source_pages=row.pages,source_quote=row.quote,source_note=row.note,source_fingerprint=row.fingerprint,source_title=row.title))
        after=rows[-1].id


def downgrade():
    if op.get_bind().execute(sa.text("SELECT 1 FROM historical_geography_observations LIMIT 1")).first():
        raise RuntimeError("Откат отменит проверку точной цитаты заполненной географии.")
    for name in ("source_title","source_fingerprint","source_note","source_quote","source_pages","citation_key"):
        op.drop_column(TABLE,name)
