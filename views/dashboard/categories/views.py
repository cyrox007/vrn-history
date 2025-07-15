from flask import flash, redirect, render_template, url_for
from flask.views import MethodView

from components.decorators.auth import login_required
from components.decorators.db import get_session
from components.forms.category import CategoryForm
from components.models.category import Category

class DashboardCategoriesList(MethodView):
    @login_required
    def get(self):
        return
    
class CategoriesCreateDashboardView(MethodView):
    @login_required
    @get_session
    def get(self, current_user, db_session, parent_id=None):
        form = CategoryForm()

        # Получаем дерево категорий
        category_tree = Category.get_all_with_tree(db_session)

        # Формируем список категорий для SelectField
        def flatten_tree(tree, prefix="", flat_list=None):
            if flat_list is None:
                flat_list = [("", "Без родителя")]
            for node in tree:
                flat_list.append((node["category"].id, f"{prefix} {node['category'].name}"))
                if node["children"]:
                    flatten_tree(node["children"], prefix + "─ ", flat_list)
            return flat_list

        form.parent_id.choices = flatten_tree(category_tree)

        # Устанавливаем значение по умолчанию для parent_id
        if parent_id:
            form.parent_id.data = parent_id

        return render_template(
            'admin/categories/create.html',
            current_user=current_user,
            form=form,
            parent_id=parent_id
        )

    @login_required
    @get_session
    def post(self, current_user, db_session, parent_id=None):
        form = CategoryForm()

        # Получаем дерево для заполнения списка
        category_tree = Category.get_all_with_tree(db_session)

        def flatten_tree(tree, prefix="", flat_list=None):
            if flat_list is None:
                flat_list = [("", "Без родителя")]
            for node in tree:
                flat_list.append((node["category"].id, f"{prefix} {node['category'].name}"))
                if node["children"]:
                    flatten_tree(node["children"], prefix + "─ ", flat_list)
            return flat_list

        form.parent_id.choices = flatten_tree(category_tree)

        if form.validate_on_submit():
            category = Category.insert_category(
                db_session=db_session,
                name=form.name.data,
                slug=form.slug.data or None,
                description=form.description.data,
                parent_id=form.parent_id.data or None  # <-- Берём из формы
            )
            if not category:
                flash("Ошибка при создании категории", "error")
                return render_template(
                    'admin/categories/create.html',
                    current_user=current_user,
                    form=form,
                    parent_id=parent_id
                )

            flash("Категория успешно создана", "success")
            return redirect(url_for('admin.articles_list', category_id=category.id))

        return render_template(
            'admin/categories/create.html',
            current_user=current_user,
            form=form,
            parent_id=parent_id
        )