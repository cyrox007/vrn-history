"""А02.5: сохранять исходный вид точной ссылки при удалении её записи."""
from alembic import op
import sqlalchemy as sa

revision = "a025c69ref01"
down_revision = "a02r01c69e01"
branch_labels = None
depends_on = None

TABLE = "historical_assertion_evidence"
CHECK = "ck_assertion_evidence_citation_scope"
PREDICATE = ("citation_scope IN ('source','article','event','unknown') AND "
             "(article_citation_id IS NULL OR citation_scope = 'article') AND "
             "(event_citation_id IS NULL OR citation_scope = 'event')")


def upgrade():
    op.add_column(TABLE, sa.Column("citation_scope", sa.String(16), nullable=False,
                                  server_default="unknown"))
    bind=op.get_bind()
    evidence=sa.table(TABLE,sa.column("id",sa.Integer),sa.column("assertion_id",sa.Integer),
        sa.column("article_citation_id",sa.Integer),sa.column("event_citation_id",sa.Integer),
        sa.column("citation_scope",sa.String))
    bind.execute(evidence.update().where(evidence.c.article_citation_id.is_not(None)).values(citation_scope="article"))
    bind.execute(evidence.update().where(evidence.c.event_citation_id.is_not(None)).values(citation_scope="event"))
    # Ранее утраченные ссылки можно классифицировать только по явной
    # исторической записи существования точной цитаты того же доказательства.
    unresolved={i:a for i,a in bind.execute(sa.select(evidence.c.id,evidence.c.assertion_id)
        .where(evidence.c.citation_scope=="unknown"))}
    decisions=sa.table("historical_assertion_decisions",sa.column("assertion_id",sa.Integer),
        sa.column("evidence_snapshot",sa.JSON))
    kinds={}
    if unresolved:
        for assertion_id,snapshot in bind.execute(sa.select(decisions.c.assertion_id,decisions.c.evidence_snapshot)):
            if not isinstance(snapshot,list):
                continue
            for item in snapshot:
                if not isinstance(item,dict) or type(item.get("id")) is not int or unresolved.get(item["id"])!=assertion_id:
                    continue
                kind=("article" if item.get("article_citation_id") is not None else
                      "event" if item.get("event_citation_id") is not None else None)
                if kind:
                    kinds.setdefault(item["id"],set()).add(kind)
    for i,options in kinds.items():
        if len(options)==1:
            bind.execute(evidence.update().where(evidence.c.id==i).values(citation_scope=next(iter(options))))
    # NULL без доказательства первоначального вида ссылки не подменяем типом
    # source: это может быть как прямая, так и удалённая точная ссылка.
    op.create_check_constraint(CHECK,TABLE,PREDICATE)


def downgrade():
    unsafe=op.get_bind().scalar(sa.text(
        "SELECT count(*) FROM historical_assertion_evidence WHERE citation_scope='unknown' "
        "OR (citation_scope='article' AND article_citation_id IS NULL) "
        "OR (citation_scope='event' AND event_citation_id IS NULL)"))
    if unsafe:
        raise RuntimeError("Нельзя потерять сведения об утраченных/неустановленных ссылках; восстановите согласованную резервную копию")
    op.drop_constraint(CHECK,TABLE,type_="check")
    op.drop_column(TABLE,"citation_scope")
