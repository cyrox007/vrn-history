"""Exact confirmation snapshots used by scientific adjuncts.

SQL null-safe equality checks every input of the stored digest before counts,
paging or limits. No backend-specific hash extension or collation-dependent
normalization is required.
"""
from components.models import Article, ArticleCitation, ResearchSource
from services.research_locator import digest


def citation_token(citation,article,source):
    return digest([citation.id,article.id,citation.citation_key,citation.pages,citation.quote,citation.note,
                   source.id,source.fingerprint,source.title])


def citation_snapshot(citation,article,source):
    return dict(citation_id=citation.id,source_article_id=article.id,source_id=source.id,
                citation_key=citation.citation_key,source_pages=citation.pages,source_quote=citation.quote,
                source_note=citation.note,source_fingerprint=source.fingerprint,source_title=source.title,
                citation_token=citation_token(citation,article,source))


def binding_conditions(model):
    """Call only on a query joined to the current citation, article and source."""
    return (
        model.citation_token.is_not(None),
        model.citation_id==ArticleCitation.id,
        model.source_article_id==Article.id,
        model.source_id==ResearchSource.id,
        model.citation_key==ArticleCitation.citation_key,
        model.source_pages.is_not_distinct_from(ArticleCitation.pages),
        model.source_quote.is_not_distinct_from(ArticleCitation.quote),
        model.source_note.is_not_distinct_from(ArticleCitation.note),
        model.source_fingerprint==ResearchSource.fingerprint,
        model.source_title==ResearchSource.title,
    )
