from flask import render_template
from flask.views import MethodView

from components.decorators.db import get_session
from components.models.article import Article
from components.models.category import Category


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

        # categories = Category.get_all(db_session)
        category_tree = Category.get_all_with_tree(db_session)
        return render_template(
            'public/home/index.html', 
            articles=latest_articles,
            nav_categories=category_tree 
        )