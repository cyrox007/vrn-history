"""Small public card orchestration; no research state or separate index."""
from dataclasses import dataclass
from collections import defaultdict
from sqlalchemy.orm import joinedload, load_only
from components.models import Article, ArticleCitation, ArticleSource
from services.bibliographic_formatter import article_bibliography

MAX_CARD_PROFILES=100
MAX_CARD_BIBLIOGRAPHY=200
# Bound raw work independently of the visible deduplicated bibliography.
MAX_CARD_BIBLIOGRAPHY_ROWS=2000


@dataclass(frozen=True)
class CardReference:
    article: Article
    reference: str
    url: str | None
    source_id: int | None
    locators: tuple[str, ...] = ()


def public_card_bibliography(db, articles):
    """Citations from the shown, currently published articles; legacy stays labelled."""
    ids=[article.id for article in articles]
    canonical=db.query(ArticleCitation).filter(ArticleCitation.article_id.in_(ids),
        ArticleCitation.article.has(Article.status=="published")).options(
        load_only(ArticleCitation.id,ArticleCitation.article_id,
            ArticleCitation.source_id,ArticleCitation.pages,ArticleCitation.note,ArticleCitation.position),
        joinedload(ArticleCitation.source),joinedload(ArticleCitation.article).load_only(
            Article.id,Article.title,Article.slug,Article.status,Article.category_id).joinedload(Article.category)
    ).order_by(ArticleCitation.article_id,ArticleCitation.position,ArticleCitation.id
    ).limit(MAX_CARD_BIBLIOGRAPHY_ROWS+1).execution_options(populate_existing=True).all()
    if len(canonical)>MAX_CARD_BIBLIOGRAPHY_ROWS:
        return (),(),True
    legacy=db.query(ArticleSource).filter(ArticleSource.article_id.in_(ids),
        ArticleSource.article.has(Article.status=="published")).options(
        load_only(ArticleSource.id,ArticleSource.article_id,ArticleSource.title,ArticleSource.publication,
            ArticleSource.publication_year,ArticleSource.issue,ArticleSource.pages,ArticleSource.archive_code,ArticleSource.url,ArticleSource.note,ArticleSource.position),
        joinedload(ArticleSource.article).load_only(Article.id,Article.title,Article.slug,
            Article.status,Article.category_id).joinedload(Article.category)
    ).order_by(ArticleSource.article_id,ArticleSource.position,ArticleSource.id
    ).limit(MAX_CARD_BIBLIOGRAPHY_ROWS-len(canonical)+1).execution_options(populate_existing=True).all()
    if len(canonical)+len(legacy)>MAX_CARD_BIBLIOGRAPHY_ROWS:
        return (),(),True
    by_article = defaultdict(lambda: ([], []))
    published = {}
    for citation in canonical:
        by_article[citation.article_id][1].append(citation)
        published[citation.article_id] = citation.article
    for source in legacy:
        by_article[source.article_id][0].append(source)
        published[source.article_id] = source.article
    structured, previous = [], []
    # Deduplicate within each publication: the same source cited by two
    # different articles still needs both article links and its own locators.
    for article_id in sorted(by_article):
        sources, citations = by_article[article_id]
        for entry in article_bibliography(sources, citations):
            item = CardReference(published[article_id], entry.reference.text,
                entry.reference.url, entry.source_id,
                tuple(dict.fromkeys(pages for pages, _ in entry.locators if pages)))
            (structured if entry.source_id is not None else previous).append(item)
            if len(structured)+len(previous)>MAX_CARD_BIBLIOGRAPHY:
                return (),(),True
    return tuple(structured),tuple(previous),False



def selection_summary(entries):
    """Counts describe only visible records, not persons or historical rates."""
    return dict(records=len(entries), cited=sum(bool(item.citations) for item in entries),
                uncertain=sum(item.uncertain for item in entries))
