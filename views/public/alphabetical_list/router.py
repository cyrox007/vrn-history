from flask import Flask
from views.public.alphabetical_list import views


def install(app:Flask):
    app.add_url_rule(
        "/alphabetical_list",
        view_func=views.AlphabeticalListPage.as_view("public.alphabetical")
    )