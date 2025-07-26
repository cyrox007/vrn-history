from flask import Flask
from views.public.sitemap import views

def install(app: Flask):
    app.add_url_rule(
        '/sitemap.xml', 
        view_func=views.Sitemap.as_view('public.sitemap')
    )