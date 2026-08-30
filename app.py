import math
from flask import Flask, abort, render_template
from flask_caching import Cache

from setting import config, cache
from utils.date_convertor import local_datetime, format_datetime_ru

def create_app() -> Flask:
    from views.public.home import router as public_home
    from views.public.article import router as public_article
    from views.public.SEO import router as public_SEO
    from views.public.search import router as public_search
    from views.public.alphabetical_list import router as public_alphabetical_list_router
        
    from views.dashboard.home import router as dashboard_home
    from views.dashboard.users import router as dashboard_user
    from views.dashboard.articles import router as dashboard_articles
    from views.dashboard.categories import router as dashboard_categories
    from views.dashboard.settings import router as dashboard_settings
    from views.dashboard.track import router as dashboard_track
    
    app = Flask(__name__, static_folder='static')
    app.config.from_mapping(
        SECRET_KEY=config.SECRET_KEY
    )

    # Загружаем REDIS_URL из настроек или напрямую из env
    app.config['CACHE_TYPE'] = 'RedisCache'
    app.config['CACHE_REDIS_URL'] = config.REDIS_URL or 'redis://localhost:6379/0'

    # Инициализируем кэш с приложением
    cache.init_app(app)

    app.jinja_env.filters['local_datetime'] = local_datetime
    app.jinja_env.filters['strftime_ru'] = format_datetime_ru

    # === Добавляем математические фильтры ===
    @app.template_filter('sin')
    def sin_filter(value):
        return math.sin(math.radians(value))

    @app.template_filter('cos')
    def cos_filter(value):
        return math.cos(math.radians(value))

    @app.template_filter('radians')
    def radians_filter(value):
        return math.radians(value)

    public_home.install(app)
    public_article.install(app)
    public_SEO.install(app)
    public_search.install(app)
    public_alphabetical_list_router.install(app)

    dashboard_home.install(app)
    dashboard_user.install(app)
    dashboard_articles.install(app)
    dashboard_categories.install(app)
    dashboard_settings.install(app)
    dashboard_track.install(app)

    # === ОБРАБОТЧИК 404 ===
    @app.errorhandler(404)
    def not_found(error):
        return render_template('public/errors/404.html'), 404

    # Можно добавить и другие ошибки (опционально)
    @app.errorhandler(500)
    def internal_error(error):
        return render_template('public/errors/500.html'), 500

    return app
