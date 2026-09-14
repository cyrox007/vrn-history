from flask import Flask

from views.public.entities.views import HistoricalEntityDetail, HistoricalMap


def install(app: Flask):
    app.add_url_rule(
        "/map",
        view_func=HistoricalMap.as_view("public.historical_map"),
    )
    app.add_url_rule(
        "/people/<entity_slug>",
        view_func=HistoricalEntityDetail.as_view(
            "public.person_detail", entity_kind="person"
        ),
    )
    app.add_url_rule(
        "/churches/<entity_slug>",
        view_func=HistoricalEntityDetail.as_view(
            "public.church_detail", entity_kind="church"
        ),
    )
    app.add_url_rule(
        "/places/<entity_slug>",
        view_func=HistoricalEntityDetail.as_view(
            "public.place_detail", entity_kind="place"
        ),
    )
