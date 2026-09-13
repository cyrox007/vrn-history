from flask import Flask
from views.dashboard.articles import views
from views.dashboard.articles import autosave_api

from setting import config


def install(app: Flask):
    app.add_url_rule(
        f'{config.ADMIN_ROUTE_PREFIX}/articles',
        view_func=views.ArticlesListDashboardView.as_view('admin.articles_list')
    )
    app.add_url_rule(
        f'{config.ADMIN_ROUTE_PREFIX}/article/create',
        view_func=views.ArticleCreateDashboardView.as_view('admin.articles_create')
    )
    app.add_url_rule(
        f'{config.ADMIN_ROUTE_PREFIX}/article/check-slug',
        view_func=views.ArticleCheckSlugDashboardView.as_view('admin.articles_check-slug')
    )
    app.add_url_rule(
        f'{config.ADMIN_ROUTE_PREFIX}/article/relation-search',
        view_func=views.ArticleRelationSearchDashboardView.as_view('admin.articles_relation_search')
    )
    app.add_url_rule(
        f'{config.ADMIN_ROUTE_PREFIX}/article/<int:article_id>/edit',
        view_func=views.ArticleEditDashboardView.as_view('admin.articles_edit')
    )
    app.add_url_rule(
        f'{config.ADMIN_ROUTE_PREFIX}/article/<int:article_id>/delete',
        view_func=views.ArticleDeleteDashboardView.as_view('admin.articles_delete')
    )
    app.add_url_rule(
        f'{config.ADMIN_ROUTE_PREFIX}/article/autosave',
        view_func=autosave_api.ArticleAutosaveView.as_view('admin.article_autosave')
    )
