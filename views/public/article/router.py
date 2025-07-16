from flask import Flask

from views.public.article import views

def install(app: Flask):
    app.add_url_rule(
        "/category/<category_slug>", 
        view_func=views.ArticlesByCategory.as_view("public.articles_by_category")
    )
    app.add_url_rule(
        "/<category_slug>/<article_slug>", 
        view_func=views.ArticleDetail.as_view("public.article_detail_with_category")
    )
    app.add_url_rule(
        "/article/<article_slug>", 
        view_func=views.ArticleDetail.as_view("public.article_detail")
    )