from flask import Flask
from views.dashboard.track import views

def install(app: Flask):
    app.add_url_rule('/special/track-view', view_func=views.TrackView.as_view('public.track_view'), methods=['POST'])