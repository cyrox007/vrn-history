from flask import Flask

from views.dashboard.categories import views

def install(app: Flask):
    """ app.add_url_rule(
        '/dashboard/categories',
        view_func=views.DashboardCategoriesList.as_view('admin.categories_list')
    ) """

    app.add_url_rule(
        '/categories/create/',
        view_func=views.CategoriesCreateDashboardView.as_view('admin.categories_create'),
        methods=['GET', 'POST']
    )
    
    app.add_url_rule(
        '/categories/<int:category_id>/edit/',
        view_func=views.CategoriesEditDashboardView.as_view('admin.categories_edit'),
        methods=['GET', 'POST']
    )