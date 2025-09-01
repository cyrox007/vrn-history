from flask import Flask
from setting import config
from utils.logger import setup_logger
from utils.date_convertor import local_datetime, format_datetime_ru



def create_app() -> Flask:
    from views.public.home import router as public_home
    from views.public.article import router as public_article
    from views.public.sitemap import router as public_sitemap
    from views.public.search import router as public_search

    from views.dashboard.home import router as dashboard_home
    from views.dashboard.users import router as dashboard_user
    from views.dashboard.articles import router as dashboard_articles
    from views.dashboard.categories import router as dashboard_categories
    from views.dashboard.settings import router as dashboard_settings
    
    app = Flask(__name__, static_folder='static')
    app.config.from_mapping(
        SECRET_KEY=config.SECRET_KEY
    )

    app.jinja_env.filters['local_datetime'] = local_datetime
    app.jinja_env.filters['strftime_ru'] = format_datetime_ru
    setup_logger(app)

    public_home.install(app)
    public_article.install(app)
    public_sitemap.install(app)
    public_search.install(app)

    dashboard_home.install(app)
    dashboard_user.install(app)
    dashboard_articles.install(app)
    dashboard_categories.install(app)
    dashboard_settings.install(app)

    return app