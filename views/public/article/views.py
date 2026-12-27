from datetime import date
from flask.views import MethodView
from flask import abort, redirect, render_template, request, url_for
from components.decorators.db import get_session
from components.models.article import Article
from utils.recommendations import get_article_recommendations
from services.article_footnotes import render_article_footnotes
from services.article_discussion import comments_enabled,public_comments
from services.dictionary import decorate_article
from services.citation_templates import active_pattern
from services.bibliographic_formatter import article_bibliography, article_reference, format_author_name
from utils.seo import article_public_url, research_citations_for_schema
from services.public_sources import get_public_source_ids
from services.archive_pages import page_links
from services.public_historical_assertions import get_public_article_assertions
from services.article_audio import public_audio_info
from views.article_audio import feature_enabled
from services.public_content import (
    get_public_article,
    get_public_category_page,
    get_public_category_tree,
)


class ArticlesByCategory(MethodView):
    @get_session
    def get(self, db_session, category_slug):
        page = max(1, request.args.get('page', 1, type=int))
        payload = get_public_category_page(db_session, category_slug, page)
        if payload is None:
            abort(404)
        category = payload.category
        articles = payload.articles
        total_pages = payload.pages
        subcategories = payload.subcategories
        if page == 1 and 'page' in request.args:
            return redirect(url_for('public.articles_by_category', category_slug=category_slug), code=301)
        if page > max(1, total_pages):
            abort(404)
        breadcrumbs = Article._build_breadcrumbs(category)
        category_tree = get_public_category_tree(db_session)

        return render_template(
            "public/articles/list.html",
            nav_categories=category_tree,
            articles=articles,
            breadcrumbs=breadcrumbs,
            pages=total_pages,
            page=page,           
            category=category,
            subcategories=subcategories
        )

    
class ArticleDetail(MethodView):
    @get_session
    def get(self, db_session, article_slug, category_slug=None):
        if not article_slug:
            abort(404)
            
        # Ищем по уникальному slug независимо от категории в запрошенном URL.
        # Это позволяет перенаправлять старые адреса после переноса статьи.
        article = get_public_article(
            db_session=db_session,
            article_slug=article_slug
        )

        if not article:
            abort(404)

        # 🔄 УНИФИЦИРОВАННАЯ ЛОГИКА РЕДИРЕКТА
        canonical_url = self._get_canonical_url(article)
        current_url = self._get_current_url(category_slug, article_slug)

        if current_url != canonical_url:
            return redirect(canonical_url, code=301)

        # Хлебные крошки
        breadcrumbs = []
        if article.category:
            breadcrumbs = list(Article._build_breadcrumbs(article.category))
        
        breadcrumbs.append({
            'name': article.title,
            'slug': article.slug or ''
        })

        recommendations = get_article_recommendations(
            db_session,
            article.id,
            top_n=5,
        )
        
        category_tree = get_public_category_tree(db_session)

        today = date.today()
        is_commemoration_day = False
        if article.commemoration_date:
            # Сравниваем только день и месяц (год не важен)
            if (article.commemoration_date.month == today.month and
                article.commemoration_date.day == today.day):
                is_commemoration_day = True

        dictionary_tips=[]
        def dictionary_markup(soup):
            dictionary_tips.extend(decorate_article(db_session,article,soup,lambda entry_id:url_for('public.dictionary_detail',entry_id=entry_id)))
        article_body, footnotes = render_article_footnotes(article, source_href=lambda source_id: url_for('public.source_detail', source_id=source_id),decorate=dictionary_markup)

        historical_groups = get_public_article_assertions(db_session, article.id)
        bibliography = article_bibliography(article.sources, article.citations,
                                             legacy_source_ids=get_public_source_ids(db_session, article))

        page_pairs = [(citation.source.id, citation.pages) for citation in article.citations]
        page_pairs += [(source.source_id, locator) for source in bibliography
                       for locator, _ in source.locators if source.source_id]
        archive_page_links = page_links(db_session, page_pairs)

        return render_template(
            "public/articles/detail.html",
            archive_page_links=archive_page_links,
            nav_categories=category_tree,
            article=article,
            article_body=article_body,
            article_audio=public_audio_info(db_session,article) if feature_enabled() else None,
            footnotes=footnotes,
            dictionary_tips=dictionary_tips,
            historical_groups=historical_groups,
            bibliography=bibliography,
            schema_citations=research_citations_for_schema(bibliography, historical_groups),
            article_citation=article_reference(
                article, article_public_url(article), today, pattern=active_pattern(db_session),
            ),
            article_author_name=format_author_name(article.author),
            breadcrumbs=breadcrumbs,
            recommendations=recommendations,
            discussion_enabled=comments_enabled(),discussion_comments=public_comments(db_session,article),
            is_commemoration_day=is_commemoration_day,
            today=today
        )
    
    def _get_canonical_url(self, article):
        """Возвращает канонический URL для статьи"""
        if article.category:
            # Статьи с категорией: /category-slug/article-slug
            return url_for('public.article_detail_with_category', 
                         category_slug=article.category.slug,
                         article_slug=article.slug)
        else:
            # Статьи без категории: /articles/article-slug
            return url_for('public.article_detail', 
                         article_slug=article.slug)
        
    def _get_current_url(self, category_slug, article_slug):
        """Возвращает текущий запрошенный URL"""
        if category_slug:
            return url_for('public.article_detail_with_category',
                         category_slug=category_slug,
                         article_slug=article_slug)
        else:
            return url_for('public.article_detail',
                         article_slug=article_slug)
