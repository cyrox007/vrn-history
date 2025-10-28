from flask import Flask
from views.dashboard.categories import views

from setting import config

def install(app: Flask):
    app.add_url_rule(
        f'{config.ADMIN_ROUTE_PREFIX}/categories/create/',
        view_func=views.CategoriesCreateDashboardView.as_view('admin.categories_create'),
        methods=['GET', 'POST']
    )
    
    app.add_url_rule(
        f'{config.ADMIN_ROUTE_PREFIX}/categories/<int:category_id>/edit/',
        view_func=views.CategoriesEditDashboardView.as_view('admin.categories_edit'),
        methods=['GET', 'POST']
    )

    app.add_url_rule(
        f'{config.ADMIN_ROUTE_PREFIX}/categories/<int:category_id>/delete/',
        view_func=views.CategoriesDeleteDashboardView.as_view('admin.categories_delete'),
        methods=['POST']
    )