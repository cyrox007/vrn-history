from datetime import datetime
from flask import Response, render_template, url_for
from flask import send_from_directory
from flask.views import MethodView
from sqlalchemy import func

from components.decorators.db import get_session
from components.models.article import Article
from components.models.category import Category


class Sitemap(MethodView):
    @get_session
    def get(self, db_session):
        pages = []

        # 1. Главная страница
        pages.append({
            'url': url_for('public.home', _external=True),
            'lastmod': datetime.now().strftime('%Y-%m-%d'),
            'changefreq': 'weekly',
            'priority': '1.0'
        })

        pages.append({
            'url': url_for('public.alphabetical', _external=True),
            'lastmod': datetime.now().strftime('%Y-%m-%d'),
            'changefreq': 'weekly',
            'priority': '1.0'
        })

        # 2. Категории
        categories = db_session.query(
            Category,
            func.max(Article.updated_at).label('last_article_update')
        ).outerjoin(Article, (Article.category_id == Category.id) & (Article.status == 'published'))\
        .group_by(Category.id).all()
        for cat, last_update in categories:
            # Используем created_at, если нет updated_at
            lastmod = last_update or datetime.now()
            pages.append({
                'url': url_for('public.articles_by_category', category_slug=cat.slug, _external=True),
                'lastmod': lastmod.strftime('%Y-%m-%d'),
                'changefreq': 'monthly',
                'priority': '0.8'
            })

        # 3. Опубликованные статьи — с иерархическим URL
        articles = db_session.query(Article).filter(Article.status == 'published').all()
        for art in articles:
            # Проверяем, есть ли категория
            if art.category:
                # Используем /category_slug/article_slug
                url = url_for(
                    'public.article_detail_with_category',
                    category_slug=art.category.slug,
                    article_slug=art.slug,
                    _external=True
                )
            else:
                # Если статья без категории — используем /article/slug
                url = url_for(
                    'public.article_detail',
                    article_slug=art.slug,
                    _external=True
                )

            updated = art.updated_at or art.created_at
            pages.append({
                'url': url,
                'lastmod': updated.strftime('%Y-%m-%d'),
                'changefreq': 'yearly',
                'priority': '0.6'
            })

        # Рендерим XML
        xml = render_template('public/sitemap.xml', pages=pages)
        return Response(xml, mimetype='application/xml')
    

class Robots(MethodView):
    def get(self):
        return send_from_directory('static', 'robots.txt')