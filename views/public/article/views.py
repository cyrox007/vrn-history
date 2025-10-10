from datetime import date
from flask.views import MethodView
from flask import abort, redirect, render_template, request, url_for
from components.decorators.db import get_session
from components.models.article import Article
from components.models.category import Category
from utils.category_cache import get_category_tree_with_session
from utils.recommendations import get_similar_articles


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
        if category_slug:
            article = db_session.query(Article).join(Category).filter(
                Category.slug == category_slug,
                Article.slug == article_slug
            ).first()
        else:
            article = db_session.query(Article).filter_by(slug=article_slug).first()

        if not article:
            abort(404)

        # Хлебные крошки
        breadcrumbs = []
        if article.category:
            breadcrumbs = list(Article._build_breadcrumbs(db_session, article.category))
        
        breadcrumbs.append({
            'name': article.title,
            'slug': article.slug
        })

        recommendations = get_similar_articles(article, Article.get_all(db_session), top_n=5)
        category_tree = get_category_tree_with_session(db_session)
        return render_template(
            "public/articles/detail.html",
            nav_categories=category_tree,
            article=article,
            breadcrumbs=breadcrumbs,
            current_date=date.today().strftime("%d.%m.%Y"),
            recommendations=recommendations
        )