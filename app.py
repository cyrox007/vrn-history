import math
from datetime import timedelta

from flask import Flask, redirect, render_template, request, send_from_directory

from setting import cache, config, csrf
from utils.date_convertor import format_datetime_ru, local_datetime
from utils.html_sanitizer import safe_rich_html
from utils.seo import (
    article_public_path,
    article_public_url,
    canonical_redirect_target,
    canonical_request_url,
    category_description_text,
    category_is_indexable,
    public_base_url,
    public_description_text,
    public_url_for,
    request_is_effectively_secure,
)


def create_app() -> Flask:
    from services.historical_relation_hooks import install_historical_relation_hooks
    from services.social_links import public_social_links
    from views.public.home import router as public_home
    from views.public.article import router as public_article
    from views.public.entities import router as public_entities
    from views.public.sources import router as public_sources
    from views.public.SEO import router as public_SEO
    from views.public.search import router as public_search
    from views.public.alphabetical_list import router as public_alphabetical_list_router

    from views.dashboard.home import router as dashboard_home
    from views.dashboard.users import router as dashboard_user
    from views.dashboard.articles import router as dashboard_articles
    from views.dashboard.categories import router as dashboard_categories
    from views.dashboard.settings import router as dashboard_settings
    from views.dashboard.track import router as dashboard_track

    config.validate()
    install_historical_relation_hooks()

    app = Flask(__name__, static_folder="static")
    app.config.from_mapping(
        SECRET_KEY=config.SECRET_KEY,
        MAX_CONTENT_LENGTH=config.MAX_CONTENT_LENGTH,
        SESSION_COOKIE_HTTPONLY=config.SESSION_COOKIE_HTTPONLY,
        SESSION_COOKIE_SECURE=config.SESSION_COOKIE_SECURE,
        SESSION_COOKIE_SAMESITE=config.SESSION_COOKIE_SAMESITE,
        PERMANENT_SESSION_LIFETIME=timedelta(
            seconds=config.PERMANENT_SESSION_LIFETIME_SECONDS
        ),
        WTF_CSRF_TIME_LIMIT=config.WTF_CSRF_TIME_LIMIT_SECONDS,
        PUBLIC_BASE_URL=config.PUBLIC_BASE_URL,
        CANONICAL_HOST_REDIRECT_ENABLED=config.CANONICAL_HOST_REDIRECT_ENABLED,
        GOOGLE_SITE_VERIFICATION=config.GOOGLE_SITE_VERIFICATION,
        THEMATIC_TELEGRAM_ENABLED=config.THEMATIC_TELEGRAM_ENABLED,
        ARTICLE_COMMENTS_ENABLED=config.ARTICLE_COMMENTS_ENABLED,
        YANDEX_SITE_VERIFICATION=config.YANDEX_SITE_VERIFICATION,
    )

    app.config.update(
        CACHE_TYPE=config.CACHE_TYPE,
        CACHE_REDIS_HOST=config.redis,
        CACHE_KEY_PREFIX=config.CACHE_KEY_PREFIX,
        CONTENT_CACHE_ENABLED=config.CONTENT_CACHE_ENABLED,
        CONTENT_CACHE_TIMEOUT=config.CONTENT_CACHE_TIMEOUT,
    )
    cache.init_app(app)
    @app.before_request
    def configure_article_editor_form_limit():
        if request.method == "POST" and request.endpoint in {
            "admin.articles_create", "admin.articles_edit", "admin.article_autosave",
        }:
            # At most 200 existing source rows (10 fields apiece), 50 relations,
            # and normal article fields. Keep the existing request byte limit.
            request.max_form_parts = 2400

    csrf.init_app(app)

    app.jinja_env.filters["local_datetime"] = local_datetime
    app.jinja_env.filters["strftime_ru"] = format_datetime_ru
    app.jinja_env.filters["safe_html"] = safe_rich_html
    app.jinja_env.globals.update(
        public_base_url=public_base_url,
        public_social_links=public_social_links,
        public_url_for=public_url_for,
        canonical_request_url=canonical_request_url,
        category_description_text=category_description_text,
        public_description_text=public_description_text,
        category_is_indexable=category_is_indexable,
        article_public_path=article_public_path,
        article_public_url=article_public_url,
    )

    @app.template_filter("sin")
    def sin_filter(value):
        return math.sin(math.radians(value))

    @app.template_filter("cos")
    def cos_filter(value):
        return math.cos(math.radians(value))

    @app.template_filter("radians")
    def radians_filter(value):
        return math.radians(value)

    def _send_article_preview(filename):
        return send_from_directory(config.UPLOAD_FOLDER, filename, max_age=3600)

    @app.get("/favicon.ico", endpoint="favicon")
    def favicon():
        response = send_from_directory(
            f"{app.static_folder}/icons",
            "favicon-v2.ico",
            mimetype="image/x-icon",
            max_age=0,
        )
        response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        return response

    @app.get("/media/previews/<path:filename>", endpoint="article_preview_media")
    def article_preview_media(filename):
        """Serve article covers independently of the server's /static mapping."""
        return _send_article_preview(filename)

    @app.get(
        "/static/uploads/previews/<path:filename>",
        endpoint="legacy_article_preview_media",
    )
    def legacy_article_preview_media(filename):
        """Keep old preview URLs working when /static requests reach Flask."""
        return _send_article_preview(filename)

    public_home.install(app)
    public_article.install(app)
    public_entities.install(app)
    public_sources.install(app)
    from views.public import dictionary
    dictionary.install(app)
    public_SEO.install(app)
    public_search.install(app)
    public_alphabetical_list_router.install(app)
    from views.public import offline
    offline.install(app)
    from views.public import api_v1
    api_v1.install(app)

    # Ролевая проверка должна предшествовать hooks редактора и аудита.
    from components.decorators.auth import install_admin_role_guard
    install_admin_role_guard(app)

    dashboard_home.install(app)
    dashboard_user.install(app)
    dashboard_articles.install(app)
    dashboard_categories.install(app)
    dashboard_settings.install(app)
    dashboard_track.install(app)
    from views import article_audio
    article_audio.install(app)
    from views import research_workspace
    research_workspace.install(app)
    from views import article_discussion
    article_discussion.install(app)

    # Публичная аналитика отправляется без Flask-сессии и имеет собственную валидацию.
    csrf.exempt(app.view_functions["public.track_view"])

    @app.before_request
    def enforce_canonical_public_origin():
        """301 from www/alternate public hosts to the single canonical origin."""
        endpoint = request.endpoint or ""
        if not endpoint.startswith("public.") or endpoint == "public.track_view":
            return None

        target = canonical_redirect_target()
        if target is not None:
            return redirect(target, code=301)
        return None

    @app.after_request
    def add_security_headers(response):
        endpoint = request.endpoint or ""
        if endpoint.startswith(("admin.", "auth.")):
            response.headers.setdefault(
                "X-Robots-Tag", "noindex, nofollow, noarchive"
            )
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        if not (endpoint.startswith("public.widget_v1_") and response.status_code == 200 and request.method in {"GET","HEAD"}):
            response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault(
            "Permissions-Policy", "camera=(), microphone=(), geolocation=()"
        )
        if request_is_effectively_secure():
            response.headers.setdefault(
                "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
            )
        return response

    @app.errorhandler(404)
    def not_found(error):
        return render_template("public/errors/404.html", header_social_links={}), 404

    @app.errorhandler(500)
    def internal_error(error):
        return render_template("public/errors/500.html", header_social_links={}), 500

    return app
