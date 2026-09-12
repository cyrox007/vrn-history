from flask import abort, flash, redirect, render_template, request, url_for
from flask.views import MethodView
from sqlalchemy.exc import IntegrityError

from components.decorators.auth import login_required
from components.decorators.db import get_session
from components.models.article import Article
from components.models.category import Category
from utils.category_cache import invalidate_category_tree
from utils.html_sanitizer import sanitize_rich_html


def _build_choices(categories, excluded_id=None):
    children_by_parent = {}
    for category in categories:
        children_by_parent.setdefault(category.parent_id, []).append(category)

    choices = [("", "Без родителя")]

    def walk(parent_id=None, prefix=""):
        for category in children_by_parent.get(parent_id, []):
            if category.id == excluded_id:
                continue
            choices.append((str(category.id), f"{prefix}{category.name}"))
            walk(category.id, prefix + "─ ")

    walk()
    return choices


def _would_create_cycle(db_session, category_id, parent_id):
    current_id = parent_id
    visited = set()
    while current_id:
        if current_id == category_id or current_id in visited:
            return True
        visited.add(current_id)
        parent = db_session.get(Category, current_id)
        current_id = parent.parent_id if parent else None
    return False


class CategoriesCreateDashboardView(MethodView):
    @login_required
    @get_session
    def get(self, current_user, db_session, parent_id=None):
        choices = _build_choices(db_session.query(Category).all())
        return render_template(
            "admin/categories/form.html",
            current_user=current_user,
            choices=choices,
            parent_id=parent_id,
        )

    @login_required
    @get_session
    def post(self, current_user, db_session, parent_id=None):
        name = request.form.get("name", "").strip()
        slug = request.form.get("slug", "").strip()
        parent_value = request.form.get("parent_id") or None
        description = sanitize_rich_html(request.form.get("description", ""))

        if not name or not slug:
            flash("Название и slug обязательны", "error")
            return redirect(url_for("admin.categories_create"))

        try:
            parent_id = int(parent_value) if parent_value else None
        except (TypeError, ValueError):
            flash("Неверно выбрана родительская категория", "error")
            return redirect(url_for("admin.categories_create"))

        if parent_id and not db_session.get(Category, parent_id):
            flash("Родительская категория не найдена", "error")
            return redirect(url_for("admin.categories_create"))

        category = Category(
            name=name,
            slug=slug,
            description=description,
            parent_id=parent_id,
        )
        db_session.add(category)
        try:
            db_session.commit()
            invalidate_category_tree()
            flash("Категория создана", "success")
            return redirect(url_for("admin.categories_edit", category_id=category.id))
        except IntegrityError:
            db_session.rollback()
            flash("Slug уже используется", "error")
            return redirect(url_for("admin.categories_create"))


class CategoriesEditDashboardView(MethodView):
    @login_required
    @get_session
    def get(self, current_user, db_session, category_id: int = 0):
        category = db_session.get(Category, category_id)
        if not category:
            abort(404)

        choices = _build_choices(
            db_session.query(Category).all(),
            excluded_id=category_id,
        )
        return render_template(
            "admin/categories/form.html",
            current_user=current_user,
            category=category,
            choices=choices,
        )

    @login_required
    @get_session
    def post(self, current_user, db_session, category_id: int = 0):
        category = db_session.get(Category, category_id)
        if not category:
            abort(404)

        name = request.form.get("name", "").strip()
        slug = request.form.get("slug", "").strip()
        parent_value = request.form.get("parent_id") or None
        description = sanitize_rich_html(request.form.get("description", ""))

        if not name or not slug:
            flash("Название и slug обязательны", "error")
            return redirect(url_for("admin.categories_edit", category_id=category_id))

        try:
            parent_id = int(parent_value) if parent_value else None
        except (TypeError, ValueError):
            flash("Неверно выбрана родительская категория", "error")
            return redirect(url_for("admin.categories_edit", category_id=category_id))

        if parent_id and not db_session.get(Category, parent_id):
            flash("Родительская категория не найдена", "error")
            return redirect(url_for("admin.categories_edit", category_id=category_id))
        if _would_create_cycle(db_session, category_id, parent_id):
            flash("Категорию нельзя поместить внутрь самой себя", "error")
            return redirect(url_for("admin.categories_edit", category_id=category_id))

        category.name = name
        category.slug = slug
        category.description = description
        category.parent_id = parent_id

        try:
            db_session.commit()
            invalidate_category_tree()
            flash("Категория обновлена", "success")
        except IntegrityError:
            db_session.rollback()
            flash("Slug уже используется", "error")

        return redirect(url_for("admin.categories_edit", category_id=category_id))


class CategoriesDeleteDashboardView(MethodView):
    @login_required
    @get_session
    def post(self, current_user, db_session, category_id: int):
        category = db_session.get(Category, category_id)
        if not category:
            abort(404)

        has_articles = (
            db_session.query(Article.id)
            .filter(Article.category_id == category_id)
            .first()
            is not None
        )
        has_children = (
            db_session.query(Category.id)
            .filter(Category.parent_id == category_id)
            .first()
            is not None
        )
        if has_articles or has_children:
            flash(
                "Категория не удалена: сначала перенесите её статьи и подкатегории.",
                "error",
            )
            return redirect(url_for("admin.articles_list", category_id=category_id))

        try:
            db_session.delete(category)
            db_session.commit()
            invalidate_category_tree()
            flash(f"Категория «{category.name}» удалена", "success")
        except Exception:
            db_session.rollback()
            flash("Не удалось удалить категорию", "error")

        return redirect(url_for("admin.articles_list"))
