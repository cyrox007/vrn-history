from flask.views import MethodView
from flask import render_template, session, redirect, url_for, request, flash
from components.models.article import Article
from database import Base

from components.decorators.auth import login_required
from components.models.user import User
""" from components.models.blog import Posts """


class MainPage(MethodView):
    def get(self):
        data = {
            "articles": [
                {
                    "title": "Кто учредил Синод — Петр или Левкин?*",
                    "description": "Анализ документов и переписка того времени...",
                    "date": "27 января 2025",
                    "tags": ["реформа", "патриарх"],
                    "category": "XVIII век",
                    "slug": "kto-uchredil-sinod",
                    "image": "https://azbyka.ru/otechnik/assets/build/html/27929/binary16.jpeg" 
                },
                {
                    "title": "Сергий Радонежский — герой или реформатор?",
                    "description": "Роль Сергия в духовном возрождении Руси...",
                    "date": "25 января 2025",
                    "tags": ["святые", "монашество"],
                    "category": "XIV век",
                    "slug": "sergij-radonezhskij",
                    "image": "https://azbyka.ru/otechnik/assets/build/html/27929/binary16.jpeg" 
                }
            ]
        }
        return render_template('home/index.html', articles=data["articles"])

class ArticlesListView(MethodView):
    def get(self):
        articles = Article.query.all()
        return render_template('admin/articles/list.html', articles=articles)

