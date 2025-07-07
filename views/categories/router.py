from flask import Flask

from views.categories import views

def install(app: Flask):
    app.add_url_rule(
        '/dashboard/categories',
        view_func=views.DashboardCategoriesList.as_view('admin.categories_list')
    )