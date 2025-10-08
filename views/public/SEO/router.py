from flask import Flask
from views.public.SEO import views

def install(app: Flask):
    app.add_url_rule(
        '/sitemap.xml', 
        view_func=views.Sitemap.as_view('public.sitemap')
    )
    app.add_url_rule(
        '/robots.txt', 
        view_func=views.Robots.as_view('public.sitemap')
    )