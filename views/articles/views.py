import os
from flask.views import MethodView
from flask import jsonify, render_template, session, redirect, url_for, request, flash

from components.forms.article import ArticleForm
from components.models.category import Category
from components.models.tags import Tag

from components.decorators.db import get_session
from components.decorators.auth import login_required
from components.models.article import Article
from utils.image_processor import save_preview_image

def generate_unique_slug(db_session, base_slug, counter=1):
    """
    Генерирует уникальный слаг, добавляя суффиксы (-1, -2 и т.д.), если основной слаг занят.
    """
    original_slug = base_slug

    while True:
        if not Article.check_slug(db_session=db_session, slug=base_slug):
            return base_slug

        # Если занят — увеличиваем счётчик
        base_slug = f"{original_slug}-{counter}"
        counter += 1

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

class ArticlesListDashboardView(MethodView):
    @login_required
    @get_session
    def get(self, current_user, db_session):
        page = request.args.get('page', default=1, type=int)
        per_page = request.args.get('per_page', default=10, type=int)
        sort = request.args.get('sort', default='id')
        order = request.args.get('order', default='asc')
        category_id = request.args.get('category_id', default=None)
        
        category_tree, current_category, breadcrumbs, articles, pages = Article.get_articles(
            db_session=db_session,
            category_id=category_id,
            page=page, 
            per_page=per_page,
            sort=sort,
            order=order
        )
        
        return render_template(
            'admin/articles/list.html',
            current_user=current_user,
            category_tree=category_tree,
            current_category=current_category,
            breadcrumbs=breadcrumbs,
            articles=articles,
            pages=pages,
            page=page,
            per_page=per_page,
            sort=sort,
            order=order
        )

class ArticleCreateDashboardView(MethodView):
    @login_required
    @get_session
    def get(self, current_user, db_session):
        form = ArticleForm()
        categories = db_session.query(Category).all()
        tags = db_session.query(Tag).all()
        # Заполняем поля выбора
        form.category.choices = [('', 'Без категории')] + [(c.id, c.name) for c in categories]
        form.tags.choices = [(t.id, t.name) for t in tags]
        return render_template('admin/articles/form.html', current_user=current_user, form=form)
    
    @login_required
    @get_session
    def post(self, current_user, db_session):
        form = ArticleForm()

        # Заполняем категории и теги через db_session
        categories = db_session.query(Category).all()
        tags = db_session.query(Tag).all()

        form.category.choices = [('', 'Без категории')] + [(c.id, c.name) for c in categories]
        form.tags.choices = [(t.id, t.name) for t in tags]

        if form.validate_on_submit():
            preview_url = None
            # Обработка превью
            if form.preview.data:
                print(form.preview.data)
                preview_url = save_preview_image(form.preview.data)
                print(preview_url)
            try:
                Article.create_with_tags_and_preview(
                    db_session=db_session,
                    title=form.title.data,
                    content=form.content.data,
                    slug=form.slug.data,
                    category_id=form.category.data or None,
                    author_id=session['user_id'],
                    tags_str=form.tags.data,
                    preview_url=preview_url
                )

                return redirect(url_for('admin.articles_list'))

            except Exception as e:
                db_session.rollback()
                print("Ошибка при создании статьи:", str(e))
                # Можно добавить flash-сообщение об ошибке

        print("❌ Ошибки формы:", form.errors)
        return render_template('admin/articles/form.html', current_user=current_user, form=form)


class ArticleEditDashboardView(MethodView):
    @login_required
    @get_session
    def get(self, current_user, db_session, article_id):
        article = db_session.query(Article).get(article_id)
        if not article:
            flash("Статья не найдена", "error")
            return redirect(url_for('admin.articles_list'))

        form = ArticleForm(obj=article)

        # Заполняем поля выбора
        categories = db_session.query(Category).all()
        tags = db_session.query(Tag).all()

        form.category.choices = [('', 'Без категории')] + [(c.id, c.name) for c in categories]
        form.tags.choices = [(t.id, t.name) for t in tags]

        return render_template(
            'admin/articles/form.html',
            current_user=current_user,
            categories=categories,
            form=form,
            article=article
        )

    @login_required
    @get_session
    def post(self, current_user, db_session, article_id):
        article = db_session.query(Article).get(article_id)
        if not article:
            flash("Статья не найдена", "error")
            return redirect(url_for('admin.articles_list'))

        form = ArticleForm()

        # Обновляем choices
        categories = db_session.query(Category).all()
        tags = db_session.query(Tag).all()

        form.category.choices = [('', 'Без категории')] + [(c.id, c.name) for c in categories]
        form.tags.choices = [(t.id, t.name) for t in tags]

        if form.validate_on_submit():
            # Ручное обновление полей
            article.title = form.title.data
            article.content = form.content.data
            article.slug = form.slug.data
            article.category_id = form.category.data or None  # поддержка "Без категории"

            # Обработка превью
            if form.preview.data:
                preview_url = save_preview_image(form.preview.data)
                print(preview_url)
                article.preview_image = preview_url

            try:
                db_session.commit()
                flash("Статья успешно обновлена", "success")
                return redirect(url_for('admin.articles_list'))
            except Exception as e:
                db_session.rollback()
                flash(f"Ошибка при обновлении статьи: {str(e)}", "error")
                print("❌ Ошибка:", str(e))

        print("❌ Ошибки формы:", form.errors)
        return render_template(
            'admin/articles/form.html',
            current_user=current_user,
            categories=categories,
            form=form,
            article=article
        )
    
class ArticleDeleteDashboardView(MethodView):
    @get_session
    def post(self, db_session, article_id):
        article = db_session.query(Article).get(article_id)
        if not article:
            flash("Статья не найдена")
            return redirect(url_for('admin.articles_list'))
        
        db_session.delete(article)
        db_session.commit()

        return redirect(url_for('admin.articles_list'))
    
class ArticleCheckSlugDashboardView(MethodView):
    @login_required
    @get_session
    def get(self, current_user, db_session):
        base_slug = request.args.get('slug')
        exists = Article.check_slug(db_session=db_session, slug=base_slug)

        if not exists:
            return jsonify({'unique': True})
        
        suggested_slug = generate_unique_slug(db_session=db_session, base_slug=base_slug)
        return jsonify({
            'unique': False,
            'suggested_slug': suggested_slug
        })