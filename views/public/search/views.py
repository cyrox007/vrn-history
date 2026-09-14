from flask import jsonify, render_template, request, url_for
from flask.views import MethodView

from components.decorators.db import get_session
from components.models.article import Article
from services.historical_entities import format_historical_event_date, public_endpoint_for_kind
from services.historical_query import HistoricalQueryInterpretation, interpret_historical_query
from services.public_content import get_public_category_tree
from services.public_search import ENTITY_KIND_LABELS, search_public_entities
from services.structured_search import (
    EVENT_TYPE_LABELS,
    list_public_search_places,
    structured_search_public_entities,
)
from utils.search import search_articles
from utils.seo import article_public_path, public_url_for


STRUCTURED_FILTER_ARGS = ("q", "kind", "event_type", "place", "year_from", "year_to")


def _parse_year_arg(name, label):
    raw = request.args.get(name, "").strip()
    if not raw:
        return None, None
    try:
        value = int(raw)
    except ValueError:
        return None, f"{label}: укажите год числом."
    if value < 1 or value > 2100:
        return None, f"{label}: допустим год от 1 до 2100."
    return value, None


def _interpretation_labels(interpretation):
    if interpretation is None:
        return []
    labels = []
    if interpretation.kind:
        labels.append(f"Тип объекта: {ENTITY_KIND_LABELS.get(interpretation.kind, interpretation.kind)}")
    if interpretation.event_type:
        labels.append(f"Факт: {EVENT_TYPE_LABELS.get(interpretation.event_type, interpretation.event_type)}")
    if interpretation.place_label:
        labels.append(f"Место: {interpretation.place_label}")
    if interpretation.year_from is not None and interpretation.year_to is not None:
        if interpretation.year_from == interpretation.year_to:
            labels.append(f"Год: {interpretation.year_from}")
        else:
            labels.append(f"Период: {interpretation.year_from}–{interpretation.year_to}")
    return labels


class StructuredSearchView(MethodView):
    @get_session
    def get(self, db_session):
        question = request.args.get("question", "").strip()
        places = list_public_search_places(db_session)
        explicit_filters = any(name in request.args for name in STRUCTURED_FILTER_ARGS)
        interpretation = (
            interpret_historical_query(question, places)
            if question
            else HistoricalQueryInterpretation()
        )
        use_interpretation = bool(question and not explicit_filters and interpretation.recognized)

        errors = []
        warnings = list(interpretation.warnings)
        if len(question) > 500:
            errors.append("Исторический вопрос слишком длинный; сократите его до 500 символов.")
        elif question and not explicit_filters and not interpretation.recognized:
            errors.append(
                "Не удалось уверенно разобрать вопрос. Используйте фильтры ниже или сформулируйте его, например: "
                "«кто служил в Покровском храме в 1890-х»."
            )

        if use_interpretation:
            query = ""
            kind = interpretation.kind or ""
            event_type = interpretation.event_type or ""
            place_entity_id = interpretation.place_entity_id
            place_raw = str(place_entity_id) if place_entity_id is not None else ""
            year_from = interpretation.year_from
            year_to = interpretation.year_to
            year_from_raw = str(year_from) if year_from is not None else ""
            year_to_raw = str(year_to) if year_to is not None else ""
        else:
            query = request.args.get("q", "").strip()
            kind = request.args.get("kind", "").strip()
            event_type = request.args.get("event_type", "").strip()
            place_raw = request.args.get("place", "").strip()
            year_from, from_error = _parse_year_arg("year_from", "Год от")
            year_to, to_error = _parse_year_arg("year_to", "Год до")
            errors.extend(error for error in (from_error, to_error) if error)
            year_from_raw = request.args.get("year_from", "").strip()
            year_to_raw = request.args.get("year_to", "").strip()
            place_entity_id = None

        if kind and kind not in ENTITY_KIND_LABELS:
            errors.append("Неизвестный тип исторического объекта.")
        if event_type and event_type not in EVENT_TYPE_LABELS:
            errors.append("Неизвестный тип исторического факта.")

        place_ids = {entity.id for entity in places}
        if place_raw and place_entity_id is None:
            try:
                place_entity_id = int(place_raw)
            except ValueError:
                errors.append("Место поиска указано неверно.")
            else:
                if place_entity_id not in place_ids:
                    errors.append("Выбранное место недоступно в публичном поиске.")
        elif place_entity_id is not None and place_entity_id not in place_ids:
            errors.append("Распознанное место недоступно в публичном поиске.")

        if year_from is not None and year_to is not None and year_from > year_to:
            errors.append("Начальный год не может быть больше конечного.")

        submitted = bool(question or any(
            request.args.get(name, "").strip() for name in STRUCTURED_FILTER_ARGS
        ))
        rows = []
        if submitted and not errors:
            for result in structured_search_public_entities(
                db_session,
                query=query,
                kind=kind or None,
                event_type=event_type or None,
                year_from=year_from,
                year_to=year_to,
                place_entity_id=place_entity_id,
            ):
                endpoint = public_endpoint_for_kind(result.entity.kind)
                if not endpoint:
                    continue
                rows.append({
                    "entity": result.entity,
                    "events": result.events,
                    "relations": result.relations,
                    "url": url_for(endpoint, entity_slug=result.entity.slug),
                    "type_label": ENTITY_KIND_LABELS.get(result.entity.kind, "Объект"),
                })

        return render_template(
            "public/search/index.html",
            title="Исследовательский поиск",
            nav_categories=get_public_category_tree(db_session),
            canonical_url=public_url_for("public.search"),
            rows=rows,
            places=places,
            kind_labels=ENTITY_KIND_LABELS,
            event_type_labels=EVENT_TYPE_LABELS,
            question=question,
            interpretation_labels=_interpretation_labels(interpretation),
            interpretation_applied=use_interpretation,
            warnings=warnings,
            filters={
                "query": query,
                "kind": kind,
                "event_type": event_type,
                "place": place_raw,
                "year_from": year_from_raw,
                "year_to": year_to_raw,
            },
            errors=errors,
            submitted=submitted,
            format_event_date=format_historical_event_date,
            article_public_path=article_public_path,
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
