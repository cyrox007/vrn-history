import os
import logging
from math import ceil

from flask.views import MethodView
from flask import jsonify, render_template, session, redirect, url_for, request, flash

from components.forms.article import ArticleForm
from components.models.category import Category
from components.models.tags import Tag
from components.decorators.db import get_session
from components.decorators.auth import login_required
from components.models.article import Article

from utils.image_processor import save_preview_image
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

def populate_form_choices(form, db_session):
    # Заполняем категории и теги через db_session
    categories = db_session.query(Category).all()
    tags = db_session.query(Tag).all()
    form.category.choices = [('', 'Без категории')] + [(c.id, c.name) for c in categories]
    form.tags.choices = [(t.id, t.name) for t in tags]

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
        form = ArticleForm()
        populate_form_choices(form, db_session)
        return render_template('admin/articles/form.html', current_user=current_user, form=form, categories=form.category.choices)
    
    @login_required
    @get_session
    def post(self, current_user, db_session):
        form = ArticleForm()
        populate_form_choices(form, db_session)

        if form.validate_on_submit():
            preview_url = None
            
            # Обработка превью
            if form.preview.data:
                preview_url = save_preview_image(form.preview.data)
            
            try:
                new_article = Article.create_with_tags_and_preview(
                    db_session=db_session,
                    title=form.title.data,
                    content=form.content.data,
                    slug=form.slug.data,
                    category_id=form.category.data or None,
                    author_id=session['user_id'],
                    tags_str=form.tags.data,
                    preview_url=preview_url,
                    status=request.form.get('status', 'published')
                )
                add_article_to_index(new_article)
                logger.info(f"Article created: ID={new_article.id}, title='{new_article.title}' by user_id={session['user_id']}")
                flash("Статья успешно создана", "success")
                return redirect(url_for('admin.articles_list'))

            except Exception as e:
                db_session.rollback()
                logger.error(f"Failed to create article: {e}", exc_info=True)
                flash("Ошибка при создании статьи. Попробуйте позже.", "error")
                
        logger.debug(f"Form errors: {form.errors}")
        flash("Форма содержит ошибки", "warning")
        return render_template(
            'admin/articles/form.html',
            current_user=current_user,
            form=form,
            categories=form.category.choices
        )


class ArticleEditDashboardView(MethodView):
    @login_required
    @get_session
    def get(self, current_user, db_session, article_id):
        article = Article.get_by_id(db_session, article_id)
        if not article:
            flash("Статья не найдена", "error")
            return redirect(url_for('admin.articles_list'))

        form = ArticleForm(obj=article)

        # Заполняем поля выбора
        populate_form_choices(form, db_session)
        
        return render_template(
            'admin/articles/form.html',
            current_user=current_user,
            categories=form.category.choices,
            form=form,
            article=article
        )

    @login_required
    @get_session
    def post(self, current_user, db_session, article_id):
        article = Article.get_by_id(db_session, article_id)
        if not article:
            flash("Статья не найдена", "error")
            return redirect(url_for('admin.articles_list'))

        form = ArticleForm()

        populate_form_choices(form, db_session)

        if form.validate_on_submit():
            # Ручное обновление полей
            article.title = form.title.data
            article.content = form.content.data
            article.slug = form.slug.data
            article.category_id = form.category.data or None  # поддержка "Без категории"
            article.status = request.form.get('status', 'published')
            
            # 🔥 Обработка удаления превью
            if request.form.get('remove_preview'):
                if article.preview_image:
                    # Путь к файлу
                    preview_path = os.path.join(config.UPLOAD_FOLDER, article.preview_image)
                    if os.path.exists(preview_path):
                        os.remove(preview_path)
                    article.preview_image = None

            # Обработка превью
            if form.preview.data:
                preview_url = save_preview_image(form.preview.data)
                article.preview_image = preview_url

            try:
                db_session.commit()
                flash("Статья успешно обновлена", "success")
                add_article_to_index(article)
                return redirect(url_for('admin.articles_list'))
            except Exception as e:
                db_session.rollback()
                logger.error(f"Failed to edit article: {e}", exc_info=True)
                flash(f"Ошибка при обновлении статьи: {str(e)}", "error")

        logger.debug(f"Form errors: {form.errors}")
        return render_template(
            'admin/articles/form.html',
            current_user=current_user,
            categories=form.category.choices,
            form=form,
            article=article
        )
    
class ArticleDeleteDashboardView(MethodView):
    @login_required
    @get_session
    def post(self, db_session, article_id):
        article = Article.get_by_id(db_session, article_id)
        if not article:
            flash("Статья не найдена")
            return redirect(url_for('admin.articles_list'))
        
        db_session.delete(article)
        db_session.commit()
        delete_article_from_index(article_id)
        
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