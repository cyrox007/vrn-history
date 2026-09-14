from flask import Flask
from views.public.search import views

def install(app: Flask):
    app.add_url_rule(
        '/search',
        view_func=views.SearchPage.as_view('public.search')
    )
    app.add_url_rule(
        '/search/suggest',
        view_func=views.SearchAjaxView.as_view('public.search_suggest')
    )