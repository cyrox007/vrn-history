from flask import Flask, request
from views.dashboard.settings import views, activity_redis as activity, live_state, historical_map
from views.dashboard.settings.citation import CitationSettingsView
from views.dashboard.settings.social_links import SocialLinksSettingsView
from views.dashboard.settings.system_mail import SystemMailSettingsView
from views.dashboard.settings.archive import ArchiveSourcesAdmin, ArchiveSourcePagesAdmin, ArchiveAdminImage, ArchiveAdminHistory, ArchiveAdminRevisionImage
from views.dashboard.settings.archive_ocr import ArchiveOCRAdmin, ArchiveOCRPreview
from views.dashboard.settings.archive_ocr_proposals import ArchiveOCRProposalAdmin
from services.admin_audit_hooks import install_admin_audit
from views.dashboard.settings.dictionary import DictionaryCatalogAdmin, DictionaryEntryAdmin, ArticleDictionaryAdmin
from views.dashboard.settings.geography_observations import GeographyObservationAdmin
from setting import config


def install(app: Flask):
    install_admin_audit(app)
    geo_view=GeographyObservationAdmin.as_view('admin.geography_observation')
    app.add_url_rule(f'{config.ADMIN_ROUTE_PREFIX}/settings/historical-map/<int:entity_id>/observations',view_func=geo_view,defaults={'observation_id':None})
    app.add_url_rule(f'{config.ADMIN_ROUTE_PREFIX}/settings/historical-map/<int:entity_id>/observations/<int:observation_id>',view_func=geo_view)
    app.add_url_rule(f'{config.ADMIN_ROUTE_PREFIX}/settings/dictionary',view_func=DictionaryCatalogAdmin.as_view('admin.dictionary_catalog'))
    entry_view=DictionaryEntryAdmin.as_view('admin.dictionary_entry')
    app.add_url_rule(f'{config.ADMIN_ROUTE_PREFIX}/settings/dictionary/new',view_func=entry_view,defaults={'entry_id':None})
    app.add_url_rule(f'{config.ADMIN_ROUTE_PREFIX}/settings/dictionary/<int:entry_id>',view_func=entry_view)
    app.add_url_rule(f'{config.ADMIN_ROUTE_PREFIX}/article/<int:article_id>/dictionary',view_func=ArticleDictionaryAdmin.as_view('admin.article_dictionary'))


    @app.after_request
    def prevent_admin_archive_cache(response):
        if (request.endpoint or "").startswith("admin.archive_") or request.endpoint in {"admin.dictionary_catalog","admin.dictionary_entry","admin.article_dictionary","admin.geography_observation", "admin.social_links", "admin.system_mail"}:
            response.headers["Cache-Control"] = "private, no-store"
            response.headers["X-Robots-Tag"] = "noindex, nofollow, noarchive"
        return response

    app.add_url_rule(f'{config.ADMIN_ROUTE_PREFIX}/settings/archive',
                     view_func=ArchiveSourcesAdmin.as_view('admin.archive_sources'), methods=['GET', 'POST'])
    app.add_url_rule(f'{config.ADMIN_ROUTE_PREFIX}/settings/archive/<int:source_id>',
                     view_func=ArchiveSourcePagesAdmin.as_view('admin.archive_source_pages'), methods=['GET', 'POST'])
    app.add_url_rule(f'{config.ADMIN_ROUTE_PREFIX}/settings/archive/<int:source_id>/<int:page_id>/ocr',
                     view_func=ArchiveOCRAdmin.as_view('admin.archive_ocr'), methods=['GET', 'POST'])
    app.add_url_rule(f'{config.ADMIN_ROUTE_PREFIX}/settings/archive/<int:source_id>/<int:page_id>/ocr/fragment/<int:fragment_id>/proposal',
                     view_func=ArchiveOCRProposalAdmin.as_view('admin.archive_ocr_proposal'), methods=['GET', 'POST'])
    app.add_url_rule(f'{config.ADMIN_ROUTE_PREFIX}/settings/archive/<int:source_id>/<int:page_id>/ocr/<int:revision>/preview',
                     view_func=ArchiveOCRPreview.as_view('admin.archive_ocr_preview'))
    app.add_url_rule(f'{config.ADMIN_ROUTE_PREFIX}/settings/archive/<int:source_id>/<int:page_id>/image',
                     view_func=ArchiveAdminImage.as_view('admin.archive_image'))
    app.add_url_rule(f'{config.ADMIN_ROUTE_PREFIX}/settings/archive/<int:source_id>/<int:page_id>/history',
                     view_func=ArchiveAdminHistory.as_view('admin.archive_history'))
    app.add_url_rule(f'{config.ADMIN_ROUTE_PREFIX}/settings/archive/<int:source_id>/<int:page_id>/history/<int:revision>/image',
                     view_func=ArchiveAdminRevisionImage.as_view('admin.archive_revision_image'))
    app.add_url_rule(
        f'{config.ADMIN_ROUTE_PREFIX}/settings/system-mail',
        view_func=SystemMailSettingsView.as_view('admin.system_mail'),
        methods=['GET', 'POST'],
    )
    app.add_url_rule(
        f'{config.ADMIN_ROUTE_PREFIX}/settings/social-links',
        view_func=SocialLinksSettingsView.as_view('admin.social_links'),
        methods=['GET', 'POST'],
    )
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
