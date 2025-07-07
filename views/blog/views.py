from flask.views import MethodView
from flask import render_template, session, redirect, url_for, request, flash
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

class DashboardArticlesList(MethodView):
    @login_required
    def get(self):
        return render_template()

""" class CreatePost(MethodView):
    @login_required
    def get(self):
        return render_template('home/create.html')

    @login_required
    def post(self):
        db_session = Database.connect_database()
        user = User.login(db_session, session.get('login'))
        
        title = request.form.get('title')
        body = request.form.get('body')
        
        if title is None or body is None:
            flash("Заголовок и текст не могут быть пустыми")
        
        Posts.insert_new_post(db_session, title, body, user.id)
        db_session.close()
        return redirect(url_for('index'))


class UpdatePost(MethodView):
    @login_required
    def get(self, id):
        db_session = Database.connect_database()
        user = User.login(db_session, session.get('login'))

        post = Posts.get_post(db_session, id=id)
        if user.id != post.author_id:
            return redirect(url_for('404'), 404)
        
        db_session.close()
        return render_template('blog/update.html', post=post)

    def post(self, id):
        db_session = Database.connect_database()
        
        title = request.form.get('title')
        body = request.form.get('body')
        
        Posts.update_post(db_session, id, title, body)

        db_session.close()
        return redirect(url_for('index'))


class DeletePost(MethodView):
    def post(self, id):
        db_session = Database.connect_database()
        
        Posts.delete_post(db_session, id)
        
        db_session.close()
        return redirect(url_for('index')) """