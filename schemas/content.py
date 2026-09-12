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
