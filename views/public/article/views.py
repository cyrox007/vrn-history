from flask.views import MethodView
from flask import abort, render_template
from components.decorators.db import get_session
from components.models.article import Article
from components.models.category import Category


class ArticlesByCategory(MethodView):
    @get_session
    def get(self, db_session, category_slug):
        category = db_session.query(Category).filter_by(slug=category_slug).first()
        if not category:
            abort(404)

        # Получаем статьи
        _, _, _, articles, pages = Article.get_articles(db_session=db_session, category_id=category.id, page=1, per_page=6)

        # Хлебные крошки
        breadcrumbs = Article._build_breadcrumbs(db_session, category)

        # Получаем подкатегории (дочерние категории)
        subcategories = db_session.query(Category).filter(Category.parent_id == category.id).all()

        return render_template(
            "public/articles/list.html",
            articles=articles,
            breadcrumbs=breadcrumbs,
            pages=pages,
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

        return render_template(
            "public/articles/detail.html",
            article=article,
            breadcrumbs=breadcrumbs
        )