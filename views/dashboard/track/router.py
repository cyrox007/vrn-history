from flask import Flask
from views.dashboard.track import views
from setting import config

def install(app: Flask):
    for name in ("ANALYTICS_FIRST_PARTY_ENABLED", "ANALYTICS_YANDEX_ENABLED", "ANALYTICS_YANDEX_COUNTER_ID"):
        app.config.setdefault(name, getattr(config, name))
    app.add_url_rule('/special/track-view', view_func=views.TrackView.as_view('public.track_view'), methods=['POST'])