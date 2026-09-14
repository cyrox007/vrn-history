from flask import Flask
from views.dashboard.articles import views
from views.dashboard.articles import autosave_v2 as autosave_api
from views.dashboard.articles import revisions as revision_views
from views.dashboard.articles import research_suggestions as suggestion_views
from setting import config


def install(app: Flask):
    # Снимок старой версии должен сниматься до collaboration-hook, который
    # продвигает updated_at и блокирует строку при ручном сохранении.
    revision_views.install_article_revision_hooks(app)
    autosave_api.install_article_collaboration_hooks(app)
    app.add_url_rule(f'{config.ADMIN_ROUTE_PREFIX}/articles', view_func=views.ArticlesListDashboardView.as_view('admin.articles_list'))
    app.add_url_rule(f'{config.ADMIN_ROUTE_PREFIX}/article/create', view_func=views.ArticleCreateDashboardView.as_view('admin.articles_create'))
    app.add_url_rule(f'{config.ADMIN_ROUTE_PREFIX}/article/check-slug', view_func=views.ArticleCheckSlugDashboardView.as_view('admin.articles_check-slug'))
    app.add_url_rule(f'{config.ADMIN_ROUTE_PREFIX}/article/relation-search', view_func=views.ArticleRelationSearchDashboardView.as_view('admin.articles_relation_search'))
    app.add_url_rule(f'{config.ADMIN_ROUTE_PREFIX}/article/research-suggestions', view_func=suggestion_views.ArticleResearchSuggestionsView.as_view('admin.article_research_suggestions'))
    app.add_url_rule(f'{config.ADMIN_ROUTE_PREFIX}/article/research-suggestions/refresh/<int:article_id>', view_func=suggestion_views.ArticleResearchSuggestionsRefreshView.as_view('admin.article_research_suggestions_refresh'))
    app.add_url_rule(f'{config.ADMIN_ROUTE_PREFIX}/article/research-suggestions/<int:suggestion_id>', view_func=suggestion_views.ArticleResearchSuggestionReviewView.as_view('admin.article_research_suggestion_review'))
    app.add_url_rule(f'{config.ADMIN_ROUTE_PREFIX}/article/<int:article_id>/edit', view_func=views.ArticleEditDashboardView.as_view('admin.articles_edit'))
    app.add_url_rule(f'{config.ADMIN_ROUTE_PREFIX}/article/<int:article_id>/delete', view_func=views.ArticleDeleteDashboardView.as_view('admin.articles_delete'))
    app.add_url_rule(f'{config.ADMIN_ROUTE_PREFIX}/article/autosave', view_func=autosave_api.ArticleAutosaveView.as_view('admin.article_autosave'))
    app.add_url_rule(f'{config.ADMIN_ROUTE_PREFIX}/article/<int:article_id>/history', view_func=revision_views.ArticleHistoryView.as_view('admin.article_history'))
    app.add_url_rule(f'{config.ADMIN_ROUTE_PREFIX}/article/<int:article_id>/history/<int:revision_id>', view_func=revision_views.ArticleRevisionDetailView.as_view('admin.article_revision'))
    app.add_url_rule(f'{config.ADMIN_ROUTE_PREFIX}/article/<int:article_id>/history/<int:revision_id>/restore', view_func=revision_views.ArticleRevisionRestoreView.as_view('admin.article_revision_restore'))
