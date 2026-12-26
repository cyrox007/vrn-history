from flask import Flask

from views.public.entities.views import HistoricalEntityDetail, HistoricalMap, HistoricalMapOverlay, PublicGenealogy


def install(app: Flask):
    app.add_url_rule(
        "/map",
        view_func=HistoricalMap.as_view("public.historical_map"),
    )
    app.add_url_rule("/map/overlays/<int:calibration_id>/<int:version>/image",view_func=HistoricalMapOverlay.as_view("public.historical_map_overlay"))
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
    app.add_url_rule(
        "/people/<entity_slug>/genealogy",
        view_func=PublicGenealogy.as_view("public.person_genealogy"),
    )
    app.add_url_rule(
        "/people/<entity_slug>/genealogy.ged",
        view_func=PublicGenealogy.as_view("public.person_genealogy_gedcom", export=True),
    )
