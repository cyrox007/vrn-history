"""Helpers for stable public/canonical URLs.

Search engines must see the same absolute URL regardless of the Host header used
by a client or of the scheme seen by Flask behind a reverse proxy.  All SEO
surfaces (canonical, Open Graph, JSON-LD and sitemap) go through this module.
"""
from __future__ import annotations

from collections.abc import Mapping
from urllib.parse import urlsplit

from flask import current_app, request, url_for

from services.content_quality import ContentQualityService


DEFAULT_PUBLIC_BASE_URL = "https://genealogiya-i-cerkov.ru"


def public_description_text(value: str | None, *, rich_html: bool = False) -> str:
    """Plain public snippets: normalize spaces and preserve block separation.

    Rich input must be the public article body, never private ORM notes or drafts.
    Existing bibliographic/entity captions are already plain text.
    """
    return (ContentQualityService.clean_text(value, visible_only=True) if rich_html
            else ContentQualityService.normalize_text(value))


def category_description_text(description: str | None) -> str:
    """Normalize editor markup consistently across all category SEO surfaces."""
    return ContentQualityService.clean_text(description)


def category_is_indexable(description: str | None, published_count: int, has_children: bool) -> bool:
    """A category is useful when it has public articles, children or visible text."""
    return bool(published_count or has_children or category_description_text(description))


def public_base_url() -> str:
    """Return the configured canonical origin without a trailing slash."""
    return current_app.config.get("PUBLIC_BASE_URL", DEFAULT_PUBLIC_BASE_URL).rstrip("/")


def public_url_for(endpoint: str, **values) -> str:
    """Build an absolute URL on the canonical public origin.

    Unlike Flask ``url_for(..., _external=True)``, this never inherits an
    accidental ``www`` host, HTTP scheme or an internal reverse-proxy host from
    the current request.
    """
    values.pop("_external", None)
    values.pop("_scheme", None)
    path = url_for(endpoint, _external=False, **values)
    return f"{public_base_url()}{path}"


def canonical_request_url() -> str:
    """Canonical absolute URL for the current path, without query parameters."""
    return f"{public_base_url()}{request.path}"


def _article_value(article, name: str, default=None):
    """Read article fields from ORM/Pydantic objects or mapping view models."""
    if isinstance(article, Mapping):
        return article.get(name, default)
    return getattr(article, name, default)


def article_public_path(article) -> str:
    """Return the canonical relative path for an article-like object."""
    category = _article_value(article, "category")
    if isinstance(category, Mapping):
        category_slug = category.get("slug")
    else:
        category_slug = getattr(category, "slug", None) if category else None

    if not category_slug:
        category_slug = _article_value(article, "category_slug")

    article_slug = _article_value(article, "slug")
    if category_slug:
        return url_for(
            "public.article_detail_with_category",
            category_slug=category_slug,
            article_slug=article_slug,
        )
    return url_for("public.article_detail", article_slug=article_slug)


def article_public_url(article) -> str:
    """Return the canonical absolute URL for an article-like object."""
    return f"{public_base_url()}{article_public_path(article)}"


def research_citations_for_schema(bibliography=(), historical_groups=(), *, extra_sources=()):
    """Только видимые библиографические ссылки, без превращения версий в факты.

    Передаются уже сформированные публичные проекции. Тексты свидетельств,
    редакционные пометки, исторические статусы и внутренние идентификаторы
    утверждений в машинную разметку не переносятся.
    """
    result = {}

    def add(reference, source_id=None, digital_url=None):
        if not reference:
            return
        url = (public_url_for("public.source_detail", source_id=source_id)
               if source_id is not None else digital_url)
        item = {"@type": "CreativeWork", "name": reference}
        if url:
            item["url"] = url
        result.setdefault((reference, url), item)

    for entry in bibliography:
        add(entry.reference.text, entry.source_id, entry.reference.url)
    for group in historical_groups:
        for variant in group.alternatives:
            for source in variant.sources:
                add(source.reference, source.source_id)
    for source in extra_sources:
        add(source.reference, source.source_id)
    return list(result.values())


def _forwarded_scheme() -> str | None:
    value = request.headers.get("X-Forwarded-Proto", "")
    if not value:
        return None
    return value.split(",", 1)[0].strip().lower() or None


def canonical_redirect_target() -> str | None:
    """Return a canonical redirect target when host/scheme is provably wrong.

    Scheme is compared only when HTTPS is visible directly or when the reverse
    proxy explicitly provides X-Forwarded-Proto.  This avoids an HTTPS redirect
    loop on deployments where Flask itself only sees the proxy's HTTP hop.
    """
    if not current_app.config.get("CANONICAL_HOST_REDIRECT_ENABLED", True):
        return None

    canonical = urlsplit(public_base_url())
    canonical_host = (canonical.hostname or "").lower()
    request_host = request.host.split(":", 1)[0].lower()

    forwarded_scheme = _forwarded_scheme()
    known_scheme = forwarded_scheme or (request.scheme.lower() if request.is_secure else None)

    host_mismatch = bool(canonical_host and request_host != canonical_host)
    scheme_mismatch = bool(known_scheme and canonical.scheme and known_scheme != canonical.scheme)
    if not host_mismatch and not scheme_mismatch:
        return None

    path_and_query = request.full_path if request.query_string else request.path
    if path_and_query.endswith("?"):
        path_and_query = path_and_query[:-1]
    return f"{public_base_url()}{path_and_query}"


def request_is_effectively_secure() -> bool:
    """Account for TLS termination at a trusted reverse proxy for HSTS output."""
    forwarded_scheme = _forwarded_scheme()
    return forwarded_scheme == "https" if forwarded_scheme else request.is_secure

