from flask import Flask
from setting import config
from utils.logger import setup_logger
from utils.tz_convertor import local_datetime



def create_app() -> Flask:
    from views.articles import router as articles_router
    from views.dashboard import router as dashboard_router
    from views.user import router as user_router
    from views.categories import router as categories_router
    
    app = Flask(__name__, static_folder='static')
    app.config.from_mapping(
        SECRET_KEY=config.SECRET_KEY
    )

    app.jinja_env.filters['local_datetime'] = local_datetime
    setup_logger(app)

    articles_router.install(app)
    dashboard_router.install(app)
    user_router.install(app)
    categories_router.install(app)

    return app