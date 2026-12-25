"""Small public card orchestration; no research state or separate index."""
from dataclasses import dataclass
from sqlalchemy.orm import joinedload, load_only
from components.models import Article, ArticleCitation, ArticleSource
from services.bibliographic_formatter import source_reference

MAX_CARD_PROFILES=100
MAX_CARD_BIBLIOGRAPHY=200


@dataclass(frozen=True)
class CardReference:
    article: Article
    reference: str
    url: str | None
    source_id: int | None


def public_card_bibliography(db, articles):
    """Citations from the shown, currently published articles; legacy stays labelled."""
    ids=[article.id for article in articles]
    canonical=db.query(ArticleCitation).filter(ArticleCitation.article_id.in_(ids),
        ArticleCitation.article.has(Article.status=="published")).options(
        load_only(ArticleCitation.id,ArticleCitation.article_id,
            ArticleCitation.source_id,ArticleCitation.pages,ArticleCitation.position),
        joinedload(ArticleCitation.source),joinedload(ArticleCitation.article).load_only(
            Article.id,Article.title,Article.slug,Article.status,Article.category_id).joinedload(Article.category)
    ).order_by(ArticleCitation.article_id,ArticleCitation.position,ArticleCitation.id
    ).limit(MAX_CARD_BIBLIOGRAPHY+1).execution_options(populate_existing=True).all()
    if len(canonical)>MAX_CARD_BIBLIOGRAPHY:
        return (),(),True
    legacy=db.query(ArticleSource).filter(ArticleSource.article_id.in_(ids),
        ArticleSource.article.has(Article.status=="published")).options(
        load_only(ArticleSource.id,ArticleSource.article_id,ArticleSource.title,ArticleSource.publication,
            ArticleSource.publication_year,ArticleSource.issue,ArticleSource.pages,ArticleSource.archive_code,ArticleSource.url,ArticleSource.position),
        joinedload(ArticleSource.article).load_only(Article.id,Article.title,Article.slug,
            Article.status,Article.category_id).joinedload(Article.category)
    ).order_by(ArticleSource.article_id,ArticleSource.position,ArticleSource.id
    ).limit(MAX_CARD_BIBLIOGRAPHY-len(canonical)+1).execution_options(populate_existing=True).all()
    if len(canonical)+len(legacy)>MAX_CARD_BIBLIOGRAPHY:
        return (),(),True
    def reference(row,source,source_id):
        ref=source_reference(source,pages=row.pages)
        return CardReference(row.article,ref.text,ref.url,source_id)
    return (tuple(reference(c,c.source,c.source_id) for c in canonical),
            tuple(reference(s,s,None) for s in legacy),False)


def selection_summary(entries):
    """Counts describe only visible records, not persons or historical rates."""
    return dict(records=len(entries), cited=sum(bool(item.citations) for item in entries),
                uncertain=sum(item.uncertain for item in entries))
