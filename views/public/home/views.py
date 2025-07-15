from flask import render_template
from flask.views import MethodView

from components.decorators.db import get_session
from components.models.article import Article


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
        return render_template('public/home/index.html', articles=latest_articles)