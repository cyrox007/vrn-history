from flask import Flask
from views.articles import views


def install(app: Flask):
    app.add_url_rule(
        '/',
        view_func=views.MainPage.as_view('index')
    )

    app.add_url_rule(
        '/dashboard/articles',
        view_func=views.ArticlesListDashboardView.as_view('admin.articles_list')
    )
    
    app.add_url_rule(
        '/dashboard/article/create',
        view_func=views.ArticleCreateDashboardView.as_view('admin.articles_create')
    )
    
    app.add_url_rule(
        '/dashboard/article/check-slug',
        view_func=views.ArticleCheckSlugDashboardView.as_view('admin.articles_check-slug')
    )
    
    app.add_url_rule(
        '/dashboard/article/<int:article_id>/edit',
        view_func=views.ArticleEditDashboardView.as_view('admin.articles_edit')
    )
    
    app.add_url_rule(
        '/dashboard/article/<int:article_id>/delete',
        view_func=views.ArticleDeleteDashboardView.as_view('admin.articles_delete')
    )
    