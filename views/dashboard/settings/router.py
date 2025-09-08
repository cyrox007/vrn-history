from flask import Flask
from views.dashboard.settings import views

from setting import config

def install(app: Flask):
    app.add_url_rule(
        f'{config.ADMIN_ROUTE_PREFIX}/settings/reindex',
        view_func=views.ReindexView.as_view('admin.reindex'),
        methods=['GET', 'POST']
    )
    app.add_url_rule(
        f'{config.ADMIN_ROUTE_PREFIX}/settings/reindex/progress',
        view_func=views.ReindexProgressView.as_view('admin.reindex_progress')
    )

    app.add_url_rule(
        f'{config.ADMIN_ROUTE_PREFIX}/settings/debug/db',
        view_func=views.DashboardDebugDB.as_view('admin.debug.db'),
        methods=['GET', 'POST']
    )