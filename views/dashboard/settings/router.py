from flask import Flask
from views.dashboard.settings import views, activity_redis as activity, live_state, historical_map
from views.dashboard.settings.citation import CitationSettingsView
from services.admin_audit_hooks import install_admin_audit
from setting import config


def install(app: Flask):
    install_admin_audit(app)
    app.add_url_rule(
        f'{config.ADMIN_ROUTE_PREFIX}/settings/citation',
        view_func=CitationSettingsView.as_view('admin.citation_settings'),
        methods=['GET', 'POST'],
    )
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
        f'{config.ADMIN_ROUTE_PREFIX}/settings/activity',
        view_func=activity.UserActivityListView.as_view('admin.activity_list')
    )
    app.add_url_rule(
        f'{config.ADMIN_ROUTE_PREFIX}/settings/historical-map',
        view_func=historical_map.HistoricalMapAdminView.as_view('admin.historical_map'),
        methods=['GET', 'POST']
    )
    app.add_url_rule(
        f'{config.ADMIN_ROUTE_PREFIX}/settings/live-state',
        view_func=live_state.AdminLiveStateView.as_view('admin.live_state'),
        methods=['GET', 'POST', 'DELETE']
    )
    app.add_url_rule(
        f'{config.ADMIN_ROUTE_PREFIX}/settings/debug/db',
        view_func=views.DashboardDebugDB.as_view('admin.debug.db'),
        methods=['GET', 'POST']
    )
