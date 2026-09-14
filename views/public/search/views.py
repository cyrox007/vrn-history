from dataclasses import dataclass

from flask import jsonify, render_template, request, url_for
from flask.views import MethodView

from components.decorators.db import get_session
from components.models.article import Article
from services.historical_entities import format_historical_event_date, public_endpoint_for_kind
from services.public_content import get_public_category_tree
from services.public_search import (
    ENTITY_KIND_LABELS,
    list_public_search_places,
    search_public_entities,
    search_public_entities_filtered,
)
from utils.search import search_articles
from utils.seo import public_url_for


@dataclass(frozen=True)
class SearchFilters:
    query: str = ""
    kind: str = ""
    place: str = ""
    year_from: str = ""
    year_to: str = ""


def _parse_year(value: str, label: str, errors: list[str]):
    value = (value or "").strip()
    if not value:
        return None
    try:
        year = int(value)
    except ValueError:
        errors.append(f"{label}: укажите год числом.")
        return None
    if year < 1 or year > 2100:
        errors.append(f"{label}: допустим год от 1 до 2100.")
        return None
    return year


class SearchPage(MethodView):
    @get_session
    def get(self, db_session):
        filters = SearchFilters(
            query=request.args.get("q", "").strip(),
            kind=request.args.get("kind", "").strip(),
            place=request.args.get("place", "").strip(),
            year_from=request.args.get("year_from", "").strip(),
            year_to=request.args.get("year_to", "").strip(),
        )
        submitted = any((filters.query, filters.kind, filters.place, filters.year_from, filters.year_to))
        errors = []
        places = list_public_search_places(db_session)
        public_place_ids = {place.id for place in places}

        kind = filters.kind or None
        if kind and kind not in ENTITY_KIND_LABELS:
            errors.append("Неизвестный тип исторического объекта.")

        place_entity_id = None
        if filters.place:
            try:
                place_entity_id = int(filters.place)
            except ValueError:
                errors.append("Место события указано неверно.")
            else:
                if place_entity_id not in public_place_ids:
                    errors.append("Выбранное место недоступно в публичном поиске.")

        year_from = _parse_year(filters.year_from, "Год от", errors)
        year_to = _parse_year(filters.year_to, "Год до", errors)
        if year_from is not None and year_to is not None and year_from > year_to:
            errors.append("Начальный год не может быть позже конечного.")

        rows = []
        if submitted and not errors:
            results = search_public_entities_filtered(
                db_session,
                query=filters.query,
                kind=kind,
                place_entity_id=place_entity_id,
                year_from=year_from,
                year_to=year_to,
                limit=100,
            )
            for result in results:
                endpoint = public_endpoint_for_kind(result.entity.kind)
                if not endpoint:
                    continue
                rows.append({
                    "entity": result.entity,
                    "events": result.events,
                    "type_label": ENTITY_KIND_LABELS.get(result.entity.kind, "Объект"),
                    "url": url_for(endpoint, entity_slug=result.entity.slug),
                })

        return render_template(
            "public/search/index.html",
            title="Поиск по историческим данным",
            nav_categories=get_public_category_tree(db_session),
            canonical_url=public_url_for("public.search"),
            filters=filters,
            kind_labels=ENTITY_KIND_LABELS,
            places=places,
            rows=rows,
            submitted=submitted,
            errors=errors,
            format_event_date=format_historical_event_date,
        )


class SearchAjaxView(MethodView):
    @get_session
    def get(self, db_session):
        query = request.args.get("q", "").strip()
        if len(query) < 2:
            return jsonify([])

        suggestions = []
        entities = search_public_entities(db_session, query, limit=3)
        for entity in entities:
            endpoint = public_endpoint_for_kind(entity.kind)
            if not endpoint:
                continue
            suggestions.append({
                "title": entity.canonical_name,
                "url": url_for(endpoint, entity_slug=entity.slug),
                "result_type": "entity",
                "type_label": ENTITY_KIND_LABELS.get(entity.kind, "Объект"),
                "category": "",
                "author": "",
            })

        article_limit = max(0, 5 - len(suggestions))
        results = search_articles(
            query,
            limit=article_limit,
            db_session=db_session,
            Article=Article,
        ) if article_limit else []

        for result in results:
            if result.get("category_slug"):
                article_url = url_for(
                    "public.article_detail_with_category",
                    category_slug=result["category_slug"],
                    article_slug=result["slug"],
                )
            else:
                article_url = url_for("public.article_detail", article_slug=result["slug"])

            suggestions.append({
                "title": result["title"],
                "url": article_url,
                "result_type": "article",
                "type_label": "Статья",
                "category": result.get("category", ""),
                "author": result.get("author", ""),
            })
        return jsonify(suggestions)
