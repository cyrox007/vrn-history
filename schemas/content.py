"""Public, cache-safe schemas.

These objects are deliberately independent from a SQLAlchemy session.  Views may
use attribute access as before, while the cache stores only ``model_dump`` data.
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class CacheSchema(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class CategorySchema(CacheSchema):
    id: int
    name: str
    slug: str
    description: str | None = None
    parent_id: int | None = None
    parent: CategorySchema | None = None


class TagSchema(CacheSchema):
    id: int
    name: str
    slug: str


class AuthorSchema(CacheSchema):
    user_data: dict[str, Any] = Field(default_factory=dict)


class HistoricalEntityRefSchema(CacheSchema):
    id: int
    kind: str
    canonical_name: str
    slug: str


class ArticleProfileSchema(CacheSchema):
    kind: str = "article"
    alternate_names: str | None = None
    birth_date: date | None = None
    death_date: date | None = None
    church_rank: str | None = None
    secular_name: str | None = None
    location: str | None = None
    founded_year: int | None = None
    closed_year: int | None = None
    current_state: str | None = None
    entity: HistoricalEntityRefSchema | None = None


class ArticleSourceSchema(CacheSchema):
    id: int
    title: str
    source_type: str | None = None
    publication: str | None = None
    publication_year: int | None = None
    issue: str | None = None
    pages: str | None = None
    archive_code: str | None = None
    url: str | None = None
    note: str | None = None


class RelatedArticleSchema(CacheSchema):
    id: int
    title: str
    slug: str
    category_slug: str | None = None
    relation_type: str
    note: str | None = None


class ArticleCitationSchema(CacheSchema):
    citation_key: str
    source: ArticleSourceSchema
    pages: str | None = None
    quote: str | None = None
    note: str | None = None


class ArticleSchema(CacheSchema):
    id: int
    title: str
    content: str
    slug: str
    created_at: datetime
    updated_at: datetime | None = None
    status: str
    preview_image: str | None = None
    category_id: int | None = None
    commemoration_date: date | None = None
    commemoration_type: str | None = None
    category: CategorySchema | None = None
    tags: tuple[TagSchema, ...] = ()
    author: AuthorSchema | None = None
    profile: ArticleProfileSchema | None = None
    sources: tuple[ArticleSourceSchema, ...] = ()
    citations: tuple[ArticleCitationSchema, ...] = ()
    related_articles: tuple[RelatedArticleSchema, ...] = ()


class HomePageSchema(CacheSchema):
    latest_articles: tuple[ArticleSchema, ...] = ()
    pages: int
    today_commemorations: tuple[ArticleSchema, ...] = ()
    articles_count: int


class CategoryPageSchema(CacheSchema):
    category: CategorySchema
    articles: tuple[ArticleSchema, ...] = ()
    pages: int
    subcategories: tuple[CategorySchema, ...] = ()


class ArticleDirectoryItemSchema(CacheSchema):
    title: str
    slug: str
    created_at: datetime | None = None
    updated_at: datetime | None = None
    category_slug: str | None = None
    category_name: str | None = None


class ArticleDirectorySchema(CacheSchema):
    items: tuple[ArticleDirectoryItemSchema, ...] = ()


class CategoryTreeNodeSchema(CacheSchema):
    category: CategorySchema
    children: tuple[CategoryTreeNodeSchema, ...] = ()


class CategoryTreeSchema(CacheSchema):
    nodes: tuple[CategoryTreeNodeSchema, ...] = ()
