from flask import Flask
from views.public.home import views

def install(app: Flask): 
    app.add_url_rule(
        '/',
        view_func=views.MainPage.as_view('public.home')
    )

    app.add_url_rule('/calendar/', view_func=views.CalendarPage.as_view('public.calendar'))

    app.add_url_rule(
        '/directory',
        view_func=views.DirectoryPage.as_view('public.directory')
    )