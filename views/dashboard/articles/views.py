from datetime import datetime
import os
import logging
from math import ceil
from bs4 import BeautifulSoup
import re

from flask.views import MethodView
from flask import jsonify, render_template, session, redirect, url_for, request, flash
from sqlalchemy import func

from components.models.category import Category
from components.models.tags import Tag
from components.decorators.db import get_session
from components.decorators.auth import login_required
from components.models.article import Article

from utils.image_processor import save_preview_image
from utils.html_sanitizer import sanitize_rich_html
from utils.search import add_article_to_index, delete_article_from_index

from setting import config

logger = logging.getLogger(__name__)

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

def process_tags_from_string(db_session, tags_str: str):
    """
    Принимает строку тегов через запятую, возвращает список объектов Tag.
    Создаёт новые теги при необходимости.
    """
    from utils.slug import generate_slug

    selected_tags = []
    if tags_str:
        tag_names = [t.strip() for t in tags_str.split(',') if t.strip()]
        for name in tag_names:
            tag = db_session.query(Tag).filter(func.lower(Tag.name) == func.lower(name)).first()
            if not tag:
                slug = generate_slug(name)
                counter = 1
                original_slug = slug
                while db_session.query(Tag).filter(Tag.slug == slug).first():
                    slug = f"{original_slug}-{counter}"
                    counter += 1
                tag = Tag(name=name, slug=slug)
                db_session.add(tag)
                db_session.flush()
            selected_tags.append(tag)
    return selected_tags

def get_form_context(db_session, article=None) -> dict:
    """Возвращает контекст для рендеринга формы статьи."""
    categories = db_session.query(Category).all()
    category_choices = [('', 'Без категории')] + [(c.id, c.name) for c in categories]
    tags = db_session.query(Tag).all()
    return {
        'categories': category_choices,
        'tags': tags,
        'article': article
    }

def is_empty_html(html: str) -> bool:
    if not html:
        return True

    text = BeautifulSoup(html, "html.parser").get_text(" ")

    text = text.replace("\xa0", " ")
    text = re.sub(r"\s+", "", text)

    return text == ""

class ArticlesListDashboardView(MethodView):
    @login_required
    @get_session
    def get(self, current_user, db_session):
        page = request.args.get('page', default=1, type=int)
        per_page = request.args.get('per_page', default=10, type=int)
        sort = request.args.get('sort', default='title')
        order = request.args.get('order', default='asc')
        category_id = request.args.get('category_id', default=None)
        status_filter = request.args.get('status', default='all')
        
        status_for_query = None if status_filter == 'all' else status_filter

        current_category = Category.get_category(db_session, category_id)

        # === 1. Получаем подкатегории (всегда без пагинации) ===
        if current_category:
            subcategories = Category.get_subcategories(db_session, current_category.id)
        else:
            subcategories = db_session.query(Category).filter(
                Category.parent_id.is_(None)
            ).order_by(Category.name.asc()).all()

        # === 2. Получаем ВСЕ статьи текущей категории (без пагинации!) ===
        articles_query = db_session.query(Article)
        if current_category:
            # Внутри категории — статьи с category_id = current_category.id
            articles_query = articles_query.filter(Article.category_id == current_category.id)
        else:
            # В корне — только статьи БЕЗ категории
            articles_query = articles_query.filter(Article.category_id.is_(None))
        if status_for_query:
            articles_query = articles_query.filter(Article.status == status_for_query)

        # Применяем сортировку
        if sort == 'title':
            articles_query = articles_query.order_by(
                Article.title if order == 'asc' else Article.title.desc()
            )
        elif sort == 'created_at':
            articles_query = articles_query.order_by(
                Article.created_at if order == 'asc' else Article.created_at.desc()
            )
        elif sort == 'status':
            articles_query = articles_query.order_by(
                Article.status if order == 'asc' else Article.status.desc()
            )
        else:
            articles_query = articles_query.order_by(Article.id)

        all_articles = articles_query.all()

        # === 3. Объединяем в единый список ===
        combined_items = []

        # Сначала категории
        for cat in subcategories:
            combined_items.append({
                'type': 'category',
                'data': cat
            })

        # Затем статьи
        for art in all_articles:
            combined_items.append({
                'type': 'article',
                'data': art
            })

        # === 4. Ручная пагинация ===
        total_items = len(combined_items)
        total_pages = ceil(total_items / per_page)
        start = (page - 1) * per_page
        end = start + per_page
        paginated_items = combined_items[start:end]
        
        category_tree = Category.get_all_with_tree(db_session)
        
        return render_template(
            'admin/articles/list.html',
            current_user=current_user,
            category_tree=category_tree,
            current_category=current_category,
            subcategories=subcategories,
            items=paginated_items,
            total_items=total_items,
            pages=total_pages,
            page=page,
            per_page=per_page,
            sort=sort,
            order=order,
            status_filter=status_filter
        )
 
class ArticleCreateDashboardView(MethodView):
    @login_required
    @get_session
    def get(self, current_user, db_session):
        # Получаем категории и теги для выпадающих списков (если нужны в шаблоне)
        context = get_form_context(db_session)
        context['current_user'] = current_user
        return render_template('admin/articles/form.html', **context)
    
    @login_required
    @get_session
    def post(self, current_user, db_session):
        # === 1. Извлекаем данные из формы ===
        title = request.form.get('title', '').strip()
        content = sanitize_rich_html(request.form.get('content', '').strip())
        slug = request.form.get('slug', '').strip()
        category_id = request.form.get('category_id')
        tags_str = request.form.get('tags', '')
        status = request.form.get('status', 'published')
        remove_preview = bool(request.form.get('remove_preview'))


        # === 2. Валидация обязательных полей ===
        if not title or not slug or (status == "published" and is_empty_html(content)):
            if status == "published" and is_empty_html(content):
                flash(
                    "Нельзя опубликовать статью без содержимого.",
                    "error"
                )
                #flash("Заголовок, содержание и слаг обязательны", "error")
                context = get_form_context(db_session)
                context.update({
                    'current_user': current_user,
                    'article': None
                })
                return render_template('admin/articles/form.html', **context), 400

            flash("Заголовок и слаг обязательны", "error")
            context = get_form_context(db_session)
            context.update({"current_user": current_user, "article": None})
            return render_template('admin/articles/form.html', **context), 400

        # === 3. Обработка превью ===
        preview_url = None
        if 'preview' in request.files and request.files['preview'].filename:
            try:
                preview_url = save_preview_image(request.files['preview'])
            except ValueError as exc:
                flash(str(exc), "error")
                context = get_form_context(db_session)
                context.update({"current_user": current_user, "article": None})
                return render_template('admin/articles/form.html', **context), 400

        # === 4. Обработка новых полей месяцеслова ===
        commemoration_date = None
        commemoration_date_str = request.form.get('commemoration_date')
        if commemoration_date_str:
            try:
                commemoration_date = datetime.strptime(commemoration_date_str, '%Y-%m-%d').date()
            except ValueError:
                flash("Неверный формат даты поминовения", "warning")

        commemoration_type = request.form.get('commemoration_type') or None
            
        try:
            new_article = Article.create_with_tags_and_preview(
                db_session=db_session,
                title=title,
                content=content,
                slug=slug,
                category_id=int(category_id) if category_id else None,
                author_id=session['user_id'],
                tags_str=tags_str,
                preview_url=preview_url,
                status=status,
                commemoration_date=commemoration_date,
                commemoration_type=commemoration_type
            )
            add_article_to_index(new_article)
            logger.info(f"Article created: ID={new_article.id}, title='{new_article.title}' by user_id={session['user_id']}")
            flash("Статья успешно создана", "success")
            return redirect(url_for('admin.articles_list'))

        except Exception as e:
            db_session.rollback()
            logger.error(f"Failed to create article: {e}", exc_info=True)
            flash("Ошибка при создании статьи", "error")
            context = get_form_context(db_session)
            context.update({
                'current_user': current_user,
                'article': None
            })
            return render_template('admin/articles/form.html', **context)


class ArticleEditDashboardView(MethodView):
    @login_required
    @get_session
    def get(self, current_user, db_session, article_id):
        article = Article.get_by_id(db_session, article_id)
        if not article:
            flash("Статья не найдена", "error")
            return redirect(url_for('admin.articles_list'))

        context = get_form_context(db_session, article=article)
        context['current_user'] = current_user
        return render_template('admin/articles/form.html', **context)

    @login_required
    @get_session
    def post(self, current_user, db_session, article_id):
        article = Article.get_by_id(db_session, article_id)
        if not article:
            flash("Статья не найдена", "error")
            return redirect(url_for('admin.articles_list'))

        # === 1. Извлекаем данные ===
        title = request.form.get('title', '').strip()
        content = sanitize_rich_html(request.form.get('content', '').strip())
        slug = request.form.get('slug', '').strip()
        category_id = request.form.get('category_id')
        tags_str = request.form.get('tags', '')
        status = request.form.get('status', 'published')
        remove_preview = bool(request.form.get('remove_preview'))

        # === 2. Валидация ===
        if not title or not content or not slug:
            flash("Заголовок, содержание и слаг обязательны", "error")
            context = get_form_context(db_session, article=article)
            context['current_user'] = current_user
            return render_template('admin/articles/form.html', **context)

        # === 3. Обновляем основные поля ===
        article.title = title
        article.content = content
        article.slug = slug
        article.category_id = int(category_id) if category_id else None
        article.status = status

        # === 4. Превью ===
        if remove_preview and article.preview_image:
            preview_path = os.path.join(config.UPLOAD_FOLDER, article.preview_image)
            if os.path.exists(preview_path):
                os.remove(preview_path)
            article.preview_image = None

        if 'preview' in request.files and request.files['preview'].filename:
            try:
                preview_url = save_preview_image(request.files['preview'])
            except ValueError as exc:
                flash(str(exc), "error")
                context = get_form_context(db_session, article=article)
                context["current_user"] = current_user
                return render_template('admin/articles/form.html', **context), 400
            article.preview_image = preview_url

        # === 5. Новые поля месяцеслова ===
        commemoration_date_str = request.form.get('commemoration_date')
        if commemoration_date_str:
            try:
                article.commemoration_date = datetime.strptime(commemoration_date_str, '%Y-%m-%d').date()
            except ValueError:
                flash("Неверный формат даты поминовения", "warning")
        else:
            article.commemoration_date = None

        article.commemoration_type = request.form.get('commemoration_type') or None

        # === 6. Обновляем теги ===
        article.tags.clear()
        db_session.flush()
        new_tags = process_tags_from_string(db_session, tags_str)
        article.tags.extend(new_tags)

        # === 7. Сохраняем ===
        try:
            db_session.commit()
            if article.status == 'published':
                add_article_to_index(article)
            else:
                delete_article_from_index(article_id)

            flash("Статья успешно обновлена", "success")
            return redirect(url_for('admin.articles_list'))
        except Exception as e:
            db_session.rollback()
            logger.error(f"Failed to update article: {e}", exc_info=True)
            flash("Ошибка при обновлении статьи", "error")
            context = get_form_context(db_session, article=article)
            context['current_user'] = current_user
            return render_template('admin/articles/form.html', **context)
        

class ArticleDeleteDashboardView(MethodView):
    @login_required
    @get_session
    def post(self, current_user, db_session, article_id):
        article = Article.get_by_id(db_session, article_id)
        if not article:
            flash("Статья не найдена", "error")
            return redirect(url_for('admin.articles_list'))
        
        article.status = "deleted"
        
        try:
            db_session.commit()

            delete_article_from_index(article_id)
            flash("Статья успешно удалена", "success")
        except Exception as e:
            db_session.rollback()
            flash("Ошибка при удалении статьи", "error")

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