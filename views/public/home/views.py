from flask import render_template
from flask.views import MethodView

from components.decorators.db import get_session
from components.models.article import Article
from utils.category_cache import get_category_tree_with_session


class MainPage(MethodView):
    @get_session
    def get(self, db_session):
        # Получаем 4 последние статьи
        latest_articles, pages = Article.get_articles(
            db_session=db_session,
            page=1,
            per_page=3,
            sort='created_at',
            order='desc',
            status_filter='published'
        )

        # Получаем сегодняшние поминовения
        today_commemorations = Article.get_today_commemorations(db_session)

        num_articles = Article.articles_count(db_session)

        context = {
            'latest_articles': latest_articles,
            'pages': pages,
            'nav_categories': get_category_tree_with_session(db_session),
            'today_commemorations': today_commemorations,
            'articles_count': num_articles
        }
        
        return render_template('public/home/index.html', **context)
    
class DirectoryPage(MethodView):
    def get(self):
        context = {
            "articles": []
        }
        return render_template('/', **context)