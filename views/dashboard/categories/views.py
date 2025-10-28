from flask import abort, flash, redirect, render_template, request, session, url_for
from flask.views import MethodView
from sqlalchemy.exc import IntegrityError

from components.decorators.auth import login_required
from components.decorators.db import get_session
from components.models.article import Article
from components.models.category import Category

from utils.category_cache import invalidate_category_tree
from utils.csrf import generate_csrf_token, validate_csrf_token
from utils.search import delete_article_from_index

    
class CategoriesCreateDashboardView(MethodView):
    @login_required
    @get_session
    def get(self, current_user, db_session, parent_id=None):
        # Получаем дерево категорий
        categories = db_session.query(Category).all()

        def build_tree(items, parent_id=None):
            tree = []
            for item in items:
                if item.parent_id == parent_id:
                    node = {
                        'category': item,
                        'children': build_tree(items, parent_id=item.id)
                    }
                    tree.append(node)
            return tree

        category_tree = build_tree(categories)

        def flatten_tree(tree, prefix="", flat_list=None):
            if flat_list is None:
                flat_list = [("", "Без родителя")]
            for node in tree:
                flat_list.append((str(node["category"].id), f"{prefix} {node['category'].name}"))
                if node["children"]:
                    flatten_tree(node["children"], prefix + "─ ", flat_list)
            return flat_list

        choices = flatten_tree(category_tree)

        # Генерируем CSRF
        csrf_token = generate_csrf_token()
        session['csrf_token'] = csrf_token

        return render_template(
            'admin/categories/form.html',
            current_user=current_user,
            choices=choices,
            parent_id=parent_id,
            csrf_token=csrf_token
        )

    @login_required
    @get_session
    def post(self, current_user, db_session, parent_id=None):
        # Проверка CSRF
        if not validate_csrf_token(request.form.get('csrf_token'), session.get('csrf_token')):
            flash('Неверный CSRF-токен', 'error')
            return redirect(url_for('admin.categories_create'))

        # Собираем данные
        name = request.form.get('name', '').strip()
        slug = request.form.get('slug', '').strip()
        parent_id = request.form.get('parent_id') or None
        description = request.form.get('description', '')

        # Валидация
        if not name:
            flash('Название обязательно', 'error')
            return redirect(url_for('admin.categories_create'))
        if not slug:
            flash('Slug обязателен', 'error')
            return redirect(url_for('admin.categories_create'))

        try:
            parent_id = int(parent_id) if parent_id else None
        except ValueError:
            flash('Неверный родитель', 'error')
            return redirect(url_for('admin.categories_create'))

        # Создаём категорию
        category = Category(
            name=name,
            slug=slug,
            description=description,
            parent_id=parent_id
        )
        db_session.add(category)
        try:
            db_session.commit()
            invalidate_category_tree()
            flash('Категория создана', 'success')
            return redirect(url_for('admin.categories_edit', category_id=category.id))
        except IntegrityError:
            db_session.rollback()
            flash('Slug уже используется', 'error')
            return redirect(url_for('admin.categories_create'))
    
class CategoriesEditDashboardView(MethodView):
    @login_required
    @get_session
    def get(self, current_user, db_session, category_id: int = 0):
        category = db_session.query(Category).get(category_id)
        if not category:
            abort(404)

        # Дерево категорий
        categories = db_session.query(Category).all()

        def build_tree(items, parent_id=None):
            return [
                {
                    'category': item,
                    'children': build_tree(items, parent_id=item.id)
                }
                for item in items if item.parent_id == parent_id
            ]

        category_tree = build_tree(categories)

        def flatten_tree(tree, prefix="", flat_list=None):
            if flat_list is None:
                flat_list = [("", "Без родителя")]
            for node in tree:
                flat_list.append((str(node["category"].id), f"{prefix} {node['category'].name}"))
                if node["children"]:
                    flatten_tree(node["children"], prefix + "─ ", flat_list)
            return flat_list

        choices = flatten_tree(category_tree)

        # CSRF
        csrf_token = generate_csrf_token()
        session['csrf_token'] = csrf_token

        return render_template(
            'admin/categories/form.html',
            current_user=current_user,
            category=category,
            choices=choices,
            csrf_token=csrf_token
        )

    @login_required
    @get_session
    def post(self, current_user, db_session, category_id: int = 0):
        category = db_session.query(Category).get(category_id)
        if not category:
            abort(404)

        if not validate_csrf_token(request.form.get('csrf_token'), session.get('csrf_token')):
            flash('Неверный CSRF-токен', 'error')
            return redirect(url_for('admin.categories_edit', category_id=category_id))

        name = request.form.get('name', '').strip()
        slug = request.form.get('slug', '').strip()
        parent_id = request.form.get('parent_id') or None
        description = request.form.get('description', '')

        if not name:
            flash('Название обязательно', 'error')
        elif not slug:
            flash('Slug обязателен', 'error')
        else:
            try:
                category.name = name
                category.slug = slug
                category.description = description
                category.parent_id = int(parent_id) if parent_id else None

                db_session.add(category)
                db_session.commit()
                invalidate_category_tree()
                flash('Категория обновлена', 'success')
                return redirect(url_for('admin.categories_edit', category_id=category.id))
            except IntegrityError:
                db_session.rollback()
                flash('Slug уже используется', 'error')
            except ValueError:
                flash('Неверный родитель', 'error')

        return redirect(url_for('admin.categories_edit', category_id=category_id))
    

class CategoriesDeleteDashboardView(MethodView):
    @login_required
    @get_session
    def post(self, current_user, db_session, category_id: int):
        # 1. Получаем категорию
        category = db_session.query(Category).filter_by(id=category_id).first()
        if not category:
            flash("Категория не найдена", "error")
            return redirect(url_for('admin.articles_list'))

        # 2. Находим все статьи в этой категории (включая черновики и опубликованные)
        articles = db_session.query(Article).filter_by(category_id=category_id).all()

        # 3. Обрабатываем статьи: отвязываем и помечаем как удалённые
        for article in articles:
            article.category_id = None
            article.status = "deleted"

        # 4. Удаляем категорию из БД (жёсткое удаление)
        db_session.delete(category)

        try:
            db_session.commit()

            # 5. Опционально: удалить статьи из поискового индекса
            for article in articles:
                delete_article_from_index(str(article.id))

            flash(f"Категория «{category.name}» и все её статьи успешно удалены", "success")
        except Exception as e:
            db_session.rollback()
            flash(f"Ошибка при удалении категории {e}", "error")
            # current_app.logger.error(f"Ошибка удаления категории {category_id}: {e}")

        return redirect(url_for('admin.articles_list'))
