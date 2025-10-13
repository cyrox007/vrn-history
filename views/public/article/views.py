from datetime import date
from flask.views import MethodView
from flask import abort, redirect, render_template, request, url_for
from components.decorators.db import get_session
from components.models.article import Article
from components.models.category import Category
from utils.category_cache import get_category_tree_with_session
from utils.recommendations import get_article_recommendations


class ArticlesByCategory(MethodView):
    @get_session
    def get(self, db_session, category_slug):
        category = Category.get_by_slug(db_session, category_slug)
        if not category:
            abort(404)

        page = request.args.get('page', 1, type=int)
        page = max(page, 1)

        if page == 1 and 'page' in request.args:
            return redirect(url_for('public.articles_by_category', category_slug=category_slug), code=301)       

        # Получаем статьи
        articles, total_pages = Article.get_articles(
            db_session=db_session,
            category_id=category.id,
            page=page,
            per_page=6,
            status_filter='published'
        )

        if page > total_pages and total_pages > 0:
            abort(404)

        # Хлебные крошки
        breadcrumbs = Article._build_breadcrumbs(db_session, category)

        # Получаем подкатегории (дочерние категории)
        subcategories = db_session.query(Category).filter(Category.parent_id == category.id).all()
        category_tree = get_category_tree_with_session(db_session)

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
            
        # Запрос статьи с категорией
        article = Article.get_by_slug_with_category_check(
            db_session=db_session,
            article_slug=article_slug,
            category_slug=category_slug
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
            breadcrumbs = list(Article._build_breadcrumbs(db_session, article.category))
        
        breadcrumbs.append({
            'name': article.title,
            'slug': article.slug or ''
        })

        recommendations = get_article_recommendations(article.id, top_n=5)
        print(recommendations)
        category_tree = get_category_tree_with_session(db_session)
        return render_template(
            "public/articles/detail.html",
            nav_categories=category_tree,
            article=article,
            breadcrumbs=breadcrumbs,
            current_date=date.today().strftime("%d.%m.%Y"),
            recommendations=recommendations
        )
    
    def _get_canonical_url(self, article):
        """Возвращает канонический URL для статьи"""
        if article.category:
            # Статьи с категорией: /category-slug/article-slug
            return url_for('public.article_detail', 
                         category_slug=article.category.slug,
                         article_slug=article.slug)
        else:
            # Статьи без категории: /articles/article-slug
            return url_for('public.article_detail', 
                         article_slug=article.slug)
        
    def _get_current_url(self, category_slug, article_slug):
        """Возвращает текущий запрошенный URL"""
        if category_slug:
            return url_for('public.article_detail',
                         category_slug=category_slug,
                         article_slug=article_slug)
        else:
            return url_for('public.article_detail',
                         article_slug=article_slug)