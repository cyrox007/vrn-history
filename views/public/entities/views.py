from flask import abort, render_template, url_for
from flask.views import MethodView

from components.decorators.db import get_session
from services.historical_entities import (
    format_historical_event_date,
    get_public_entity,
    public_endpoint_for_kind,
)
from services.historical_map import get_public_map_points
from services.historical_relations import public_entity_relations
from services.public_content import get_public_category_tree
from utils.seo import public_url_for


class HistoricalEntityDetail(MethodView):
    """Public read-only card for a stable person/church/place identity."""

    def __init__(self, entity_kind):
        self.entity_kind = entity_kind

    @get_session
    def get(self, db_session, entity_slug):
        bundle = get_public_entity(db_session, self.entity_kind, entity_slug)
        if bundle is None:
            abort(404)

        endpoint = public_endpoint_for_kind(self.entity_kind)
        canonical_url = public_url_for(endpoint, entity_slug=entity_slug)
        return render_template(
            "public/entities/detail.html",
            nav_categories=get_public_category_tree(db_session),
            bundle=bundle,
            entity=bundle.entity,
            profile=bundle.primary_profile,
            articles=bundle.articles,
            events=bundle.events,
            relations=public_entity_relations(db_session, bundle.entity.id),
            geography=bundle.entity.geography,
            format_event_date=format_historical_event_date,
            canonical_url=canonical_url,
        )


class HistoricalMap(MethodView):
    """Public map of geocoded church/place entities with published evidence."""

    @get_session
    def get(self, db_session):
        points = []
        for point in get_public_map_points(db_session):
            points.append({
                "id": point.entity.id,
                "name": point.entity.canonical_name,
                "kind": point.entity.kind,
                "latitude": point.latitude,
                "longitude": point.longitude,
                "label": point.label,
                "precision": point.precision,
                "event_count": point.event_count,
                "years": list(point.years),
                "url": url_for(
                    public_endpoint_for_kind(point.entity.kind),
                    entity_slug=point.entity.slug,
                ),
            })

        return render_template(
            "public/map/index.html",
            title="Историческая карта",
            nav_categories=get_public_category_tree(db_session),
            points=points,
            canonical_url=public_url_for("public.historical_map"),
        )
