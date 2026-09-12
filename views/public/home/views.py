from flask import render_template
from flask.views import MethodView

from components.decorators.db import get_session
from services.public_content import get_public_category_tree, get_public_home


class MainPage(MethodView):
    @get_session
    def get(self, db_session):
        page = get_public_home(db_session)
        return render_template(
            'public/home/index.html',
            latest_articles=page.latest_articles,
            pages=page.pages,
            today_commemorations=page.today_commemorations,
            articles_count=page.articles_count,
            nav_categories=get_public_category_tree(db_session),
        )
    
class DirectoryPage(MethodView):
    def get(self):
        context = {
            "articles": []
        }
        return render_template('/', **context)
