from flask import render_template
from flask.views import MethodView

from components.decorators.db import get_session
from components.models.article import Article
from components.models.category import Category


class MainPage(MethodView):
    @get_session
    def get(self, db_session):
        # Получаем 2 последние статьи
        _, _, _, latest_articles, _ = Article.get_articles(
            db_session=db_session,
            page=1,
            per_page=2,
            sort='created_at',
            order='desc'
        )

        categories = Category.get_all(db_session)
        return render_template(
            'public/home/index.html', 
            articles=latest_articles,
            categories=categories 
        )