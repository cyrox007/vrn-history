from flask import Flask
from setting import config
from views.public.SEO import views

def install(app: Flask):
    app.add_url_rule(
        '/sitemap.xml', 
        view_func=views.Sitemap.as_view('public.sitemap')
    )
    app.add_url_rule(
        '/robots.txt', 
        view_func=views.Robots.as_view('public.robots')
    )
    if config.INDEXNOW_KEY:
        app.add_url_rule(
            f'/{config.INDEXNOW_KEY}.txt',
            view_func=views.IndexNowKey.as_view('public.indexnow_key')
        )