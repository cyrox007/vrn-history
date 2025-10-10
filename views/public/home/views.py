from flask import render_template
from flask.views import MethodView

from components.decorators.db import get_session
from components.models.article import Article
from utils.category_cache import get_cached_category_tree


class MainPage(MethodView):
    @get_session
    def get(self, db_session):
        # Получаем 4 последние статьи
        latest_articles, _ = Article.get_articles(
            db_session=db_session,
            page=1,
            per_page=3,
            sort='created_at',
            order='desc'
        )

        category_tree = get_cached_category_tree()
        return render_template(
            'public/home/index.html', 
            articles=latest_articles,
            nav_categories=category_tree 
        )