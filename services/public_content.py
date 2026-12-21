"""Read-only public content service with detached, cache-safe return values."""
from datetime import date

from components.models.article import Article
from components.models.category import Category
from schemas.content import (
    ArticleDirectoryItemSchema,
    ArticleDirectorySchema,
    ArticleSchema,
    ArticleCitationSchema,
    ArticleProfileSchema,
    ArticleSourceSchema,
    RelatedArticleSchema,
    AuthorSchema,
    CategoryPageSchema,
    CategorySchema,
    CategoryTreeNodeSchema,
    CategoryTreeSchema,
    HistoricalEntityRefSchema,
    HomePageSchema,
    TagSchema,
)
from utils.content_cache import get_cached_schema


PUBLIC_AUTHOR_FIELDS = (
    "firstname", "middlename", "surname", "church_rank", "is_monk"
)


def _category_schema(category, *, ancestors=False, visited=None):
    if category is None:
        return None
    visited = set() if visited is None else visited
    if category.id in visited:
        return None
    visited.add(category.id)
    return CategorySchema(
        id=category.id,
        name=category.name,
        slug=category.slug,
        description=category.description,
        parent_id=category.parent_id,
        parent=(
            _category_schema(category.parent, ancestors=True, visited=visited)
            if ancestors else None
        ),
    )


def _entity_ref(profile):
    entity = profile.entity if profile is not None else None
    if entity is None:
        return None
    return HistoricalEntityRefSchema(
        id=entity.id,
        kind=entity.kind,
        canonical_name=entity.canonical_name,
        slug=entity.slug,
    )


def _article_schema(article, *, detail=False):
    public_profile = article.author.user_data or {} if detail and article.author else {}
    return ArticleSchema(
        id=article.id,
        title=article.title,
        content=article.content,
        slug=article.slug,
        created_at=article.created_at,
        updated_at=article.updated_at,
        status=article.status,
        preview_image=article.preview_image,
        category_id=article.category_id,
        commemoration_date=article.commemoration_date,
        commemoration_type=article.commemoration_type,
        category=_category_schema(article.category, ancestors=detail),
        tags=tuple(
            TagSchema(id=tag.id, name=tag.name, slug=tag.slug)
            for tag in article.tags
        ),
        author=(
            AuthorSchema(user_data={
                field: public_profile.get(field) for field in PUBLIC_AUTHOR_FIELDS
            })
            if detail and article.author else None
        ),
        profile=(
            ArticleProfileSchema(
                kind=article.profile.kind,
                alternate_names=article.profile.alternate_names,
                birth_date=article.profile.birth_date,
                death_date=article.profile.death_date,
                church_rank=article.profile.church_rank,
                secular_name=article.profile.secular_name,
                location=article.profile.location,
                founded_year=article.profile.founded_year,
                closed_year=article.profile.closed_year,
                current_state=article.profile.current_state,
                entity=_entity_ref(article.profile),
            )
            if detail and article.profile else None
        ),
        sources=tuple(
            ArticleSourceSchema(
                id=source.id,
                title=source.title,
                publication=source.publication,
                publication_year=source.publication_year,
                issue=source.issue,
                pages=source.pages,
                archive_code=source.archive_code,
                url=source.url,
                note=source.note,
            )
            for source in (article.sources if detail else ())
        ),
        citations=tuple(
            ArticleCitationSchema(
                citation_key=citation.citation_key,
                pages=citation.pages,
                quote=citation.quote,
                note=citation.note,
                source=ArticleSourceSchema(**{
                    field: getattr(citation.source, field)
                    for field in ("id", "title", "source_type", "publication", "publication_year", "issue", "archive_code", "url")
                }),
            )
            for citation in (article.citations if detail else ())
        ),
        related_articles=tuple(
            RelatedArticleSchema(
                id=relation.related_article.id,
                title=relation.related_article.title,
                slug=relation.related_article.slug,
                category_slug=(
                    relation.related_article.category.slug
                    if relation.related_article.category else None
                ),
                relation_type=relation.relation_type,
                note=relation.note,
            )
            for relation in (article.outgoing_relations if detail else ())
            if relation.related_article.status == "published"
        ),
    )


def get_public_article(db_session, article_slug: str) -> ArticleSchema | None:
    def load():
        article = Article.get_published_by_slug(db_session, article_slug)
        return _article_schema(article, detail=True) if article is not None else None

    return get_cached_schema(
        db_session, f"article:{article_slug}", ArticleSchema, load
    )


def get_public_category_tree(db_session) -> tuple[CategoryTreeNodeSchema, ...]:
    def load():
        tree = Category.get_all_with_tree(db_session)

        def convert(nodes):
            return tuple(
                CategoryTreeNodeSchema(
                    category=_category_schema(node["category"]),
                    children=convert(node["children"]),
                )
                for node in nodes
            )

        return CategoryTreeSchema(nodes=convert(tree))

    snapshot = get_cached_schema(
        db_session, "category-tree", CategoryTreeSchema, load
    )
    return snapshot.nodes


def get_public_home(db_session) -> HomePageSchema:
    today = date.today()

    def load():
        latest, pages = Article.get_articles(
            db_session, per_page=3, sort="created_at", order="desc",
            status_filter="published",
        )
        return HomePageSchema(
            latest_articles=tuple(_article_schema(article) for article in latest),
            pages=pages,
            today_commemorations=tuple(
                _article_schema(article)
                for article in Article.get_today_commemorations(db_session, today=today)
            ),
            articles_count=Article.articles_count(db_session, status="published"),
        )

    return get_cached_schema(
        db_session, f"home:{today.isoformat()}", HomePageSchema, load
    )


def get_public_category_page(
    db_session, category_slug: str, page: int, per_page: int = 6
) -> CategoryPageSchema | None:
    page = max(1, int(page))
    per_page = min(100, max(1, int(per_page)))

    def load():
        category = Category.get_by_slug(db_session, category_slug)
        if category is None:
            return None
        articles, pages = Article.get_articles(
            db_session, category_id=category.id, page=page, per_page=per_page,
            status_filter="published",
        )
        return CategoryPageSchema(
            category=_category_schema(category, ancestors=True),
            articles=tuple(_article_schema(article) for article in articles),
            pages=pages,
            subcategories=tuple(
                _category_schema(child)
                for child in Category.get_subcategories(db_session, category.id)
            ),
        )

    return get_cached_schema(
        db_session,
        f"category:{category_slug}:{page}:{per_page}",
        CategoryPageSchema,
        load,
    )


def get_public_article_directory(db_session) -> ArticleDirectorySchema:
    """Fetch only fields used by the alphabetical directory and sitemap."""
    def load():
        rows = (
            db_session.query(
                Article.title, Article.slug, Article.created_at, Article.updated_at,
                Category.slug.label("category_slug"),
                Category.name.label("category_name"),
            )
            .outerjoin(Category, Article.category_id == Category.id)
            .filter(Article.status == "published")
            .order_by(Article.title, Article.id)
            .all()
        )
        return ArticleDirectorySchema(items=tuple(
            ArticleDirectoryItemSchema.model_validate(dict(row._mapping))
            for row in rows
        ))

    return get_cached_schema(
        db_session, "article-directory", ArticleDirectorySchema, load
    )
