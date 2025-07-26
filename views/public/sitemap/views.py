from datetime import datetime
from flask import Response, render_template, url_for
from flask.views import MethodView

from components.decorators.db import get_session
from components.models.article import Article
from components.models.category import Category


class Sitemap(MethodView):
    @get_session
    def get(self, db_session):
        # Список страниц для sitemap
        pages = []

        # 1. Главная страница
        pages.append({
            'url': url_for('public.home', _external=True),
            'lastmod': datetime.now().strftime('%Y-%m-%d'),
            'changefreq': 'weekly',
            'priority': '1.0'
        })

        # 2. Страницы категорий
        categories = db_session.query(Category).all()
        for cat in categories:
            pages.append({
                'url': url_for('public.articles_by_category', category_slug=cat.slug, _external=True),
                'lastmod': datetime.now().strftime('%Y-%m-%d'),
                'changefreq': 'monthly',
                'priority': '0.8'
            })

        # 3. Опубликованные статьи
        articles = db_session.query(Article).all()
        for art in articles:
            updated = art.updated_at or art.created_at
            pages.append({
                'url': url_for('public.article_detail', article_slug=art.slug, _external=True),
                'lastmod': updated.strftime('%Y-%m-%d'),
                'changefreq': 'yearly',
                'priority': '0.6'
            })

        # Рендерим XML через шаблон
        xml = render_template('public/sitemap.xml', pages=pages)
        return Response(xml, mimetype='application/xml')