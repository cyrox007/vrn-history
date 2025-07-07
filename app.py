from flask import Flask
from components.models.user import User
from setting import config


def create_app() -> Flask:
    from views.blog import router as blog_router
    from views.dashboard import router as dashboard_router
    from views.user import router as user_router
    from views.categories import router as categories_router
    
    app = Flask(__name__, static_folder='static')
    app.config.from_mapping(
        SECRET_KEY=config.SECRET_KEY
    )

    blog_router.install(app)
    dashboard_router.install(app)
    user_router.install(app)
    categories_router.install(app)

    return app