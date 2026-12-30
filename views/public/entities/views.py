from flask import abort, render_template, url_for, request, Response, make_response
from flask.views import MethodView

from components.decorators.db import get_session
from services.historical_entities import (
    format_historical_event_date,
    get_public_entity,
    public_endpoint_for_kind,
    public_entity_has_profile, public_entity_timeline, TimelineLimit,
)
from services.historical_map import get_public_map_points
from services.historical_relations import public_entity_relations
from services.public_content import get_public_category_tree
from services.public_historical_assertions import compare_public_entity_assertions
from services.entity_card import public_card_bibliography, selection_summary, MAX_CARD_PROFILES
from services.structured_search import EVENT_TYPE_LABELS
from components.models import HistoricalEntity, Article, ArticleProfile
from services.archive_pages import page_links
from utils.seo import article_public_url, public_url_for, research_citations_for_schema, public_description_text


_SCHEMA_TYPES = {
    "person": "Person",
    "church": "PlaceOfWorship",
    "place": "Place",
}


def _public_entity_schema(bundle, canonical_url, historical_groups=(), parish=None):
    """Schema.org projection containing only facts visible on the public card."""
    entity = bundle.entity
    profile = bundle.primary_profile
    schema = {
        "@context": "https://schema.org",
        "@type": _SCHEMA_TYPES.get(entity.kind, "Thing"),
        "@id": f"{canonical_url}#entity",
        "name": entity.canonical_name,
        "url": canonical_url,
        "description": public_description_text(
            f"{'Персона' if entity.kind == 'person' else 'Храм' if entity.kind == 'church' else 'Место'}: "
            f"{entity.canonical_name}. Историческая карточка и связанные публикации."
        ),
        "inLanguage": "ru",
        "mainEntityOfPage": {
            "@type": "WebPage",
            "@id": canonical_url,
        },
    }

    extra = ()
    if parish is not None:
        from services.parish_history import parish_visible_sources
        extra = parish_visible_sources(parish)
    citations = research_citations_for_schema(historical_groups=historical_groups, extra_sources=extra)
    if citations:
        schema["mainEntityOfPage"]["citation"] = citations

    if profile.alternate_names:
        schema["alternateName"] = profile.alternate_names

    if entity.kind == "person":
        if profile.birth_date:
            schema["birthDate"] = profile.birth_date.isoformat()
        if profile.death_date:
            schema["deathDate"] = profile.death_date.isoformat()
    elif entity.kind == "church" and profile.location:
        schema["address"] = profile.location

    geography = entity.geography
    if geography is not None:
        schema["geo"] = {
            "@type": "GeoCoordinates",
            "latitude": float(geography.latitude),
            "longitude": float(geography.longitude),
        }

    primary_article = profile.article
    if primary_article and primary_article.preview_image:
        schema["image"] = public_url_for(
            "article_preview_media",
            filename=primary_article.preview_image,
        )

    subject_of = [
        {"@type": "Article", "url": article_public_url(article)}
        for article in bundle.articles
    ]
    if subject_of:
        schema["subjectOf"] = subject_of

    return schema


class HistoricalEntityDetail(MethodView):
    """Public read-only card for a stable person/church/place identity."""

    def __init__(self, entity_kind):
        self.entity_kind = entity_kind

    @get_session
    def get(self, db_session, entity_slug):
        bundle = get_public_entity(db_session, self.entity_kind, entity_slug,
                                   include_events=False,max_profiles=MAX_CARD_PROFILES)
        if bundle is None:
            abort(404)

        endpoint = public_endpoint_for_kind(self.entity_kind)
        canonical_url = public_url_for(endpoint, entity_slug=entity_slug)
        def year_arg(key):
            raw=request.args.get(key,"").strip()
            if not raw:
                return None
            if len(raw)>4 or not raw.isascii() or not raw.isdigit() or not 1<=int(raw)<=9999:
                abort(400)
            return int(raw)
        start,end=year_arg("year_from"),year_arg("year_to")
        compare_start,compare_end=year_arg("compare_from"),year_arg("compare_to")
        comparing=compare_start is not None or compare_end is not None
        if start is not None and end is not None and start>end:
            abort(400)
        if comparing and (None in (start,end,compare_start,compare_end) or compare_start>compare_end):
            abort(400)
        event_type=request.args.get("event_type","")
        if event_type and event_type not in EVENT_TYPE_LABELS:
            abort(400)
        filtered=any(value is not None for value in (start,end,compare_start,compare_end)) or bool(event_type)
        filters=dict(year_from=start,year_to=end,compare_from=compare_start,compare_to=compare_end,event_type=event_type)
        selection_error=comparison_error=None
        timeline=comparison=()
        try:
            timeline=public_entity_timeline(db_session,bundle.entity.id,start=start,end=end,event_type=event_type or None)
        except TimelineLimit as exc:
            selection_error=str(exc)
        if comparing:
            try:
                comparison=public_entity_timeline(db_session,bundle.entity.id,start=compare_start,end=compare_end,event_type=event_type or None)
            except TimelineLimit as exc:
                comparison_error=str(exc)
        summaries=None
        if comparing and selection_error is None and comparison_error is None:
            summaries=dict(first=selection_summary(timeline),second=selection_summary(comparison),
                overlap=len({item.event.id for item in timeline}&{item.event.id for item in comparison}))
        historical_groups=()
        assertion_error=None
        try:
            historical_groups=compare_public_entity_assertions(db_session,bundle.entity.id,
                    exclude_parish=self.entity_kind=="church")
        except ValueError as exc:
            assertion_error=str(exc)
        parish=None
        year=None
        if self.entity_kind=="church":
            from services.parish_history import public_parish_history
            year=year_arg("year")
            parish=public_parish_history(db_session,bundle.entity.id,year)
        relations=()
        relations_error=None
        try:
            relations=public_entity_relations(db_session,bundle.entity.id,max_relations=100,max_evidence=300)
        except ValueError as exc:
            relations_error=str(exc)
        bibliography,legacy_bibliography,bibliography_overflow=public_card_bibliography(db_session,bundle.articles)
        archive_page_links=page_links(db_session,[(citation.source_id,citation.pages)
                 for item in (*timeline,*comparison) for citation in item.citations])
        graph=chart=None
        status_labels={}
        geography_rows=[]
        geography_overflow=False
        if self.entity_kind=="person":
            from services.genealogy import public_genealogy, public_person, STATUS_LABELS
            person=public_person(db_session,entity_slug)
            if person is None:
                abort(404)
            graph=public_genealogy(db_session,person,1)
            status_labels=STATUS_LABELS
            if len(graph.people)<=12 and not graph.incomplete:
                chart=graph.tree_layout()
        else:
            from services.geography_observations import public_observations
            from components.models.historical_geography_observation import KINDS,PRECISIONS
            from services.bibliographic_formatter import source_reference
            rows,geography_overflow=public_observations(db_session,start,end,entity_id=bundle.entity.id)
            for record,_,citation,article,source in rows[:10]:
                ref=source_reference(source,pages=citation.pages)
                geography_rows.append(dict(label=record.label,kind=KINDS[record.kind],precision=PRECISIONS[record.precision],
                    period="Дата не установлена" if record.start_year is None else str(record.start_year)
                        if record.start_year==record.end_year else f"{record.start_year}–{record.end_year}",
                    reference=ref.text,source_id=source.id))
        # Live visibility, including a publication withdrawn during projection.
        shown_ids={article.id for article in bundle.articles}
        live_ids=set(db_session.scalars(db_session.query(Article.id).join(ArticleProfile,
            ArticleProfile.article_id==Article.id).filter(Article.id.in_(shown_ids),
            Article.status=="published",ArticleProfile.entity_id==bundle.entity.id).statement))
        if live_ids!=shown_ids:
            abort(404)
        response=make_response(render_template(
            "public/entities/detail.html", archive_page_links=archive_page_links,
            nav_categories=get_public_category_tree(db_session), bundle=bundle,
            entity=bundle.entity, profile=bundle.primary_profile, articles=bundle.articles,
            timeline=timeline, comparison=comparison, comparing=comparing, summaries=summaries,
            filters=filters, event_type_labels=EVENT_TYPE_LABELS,
            selection_error=selection_error,comparison_error=comparison_error,year=year,
            historical_groups=historical_groups, assertion_error=assertion_error,
            relations=relations, relations_error=relations_error,
            bibliography=bibliography,legacy_bibliography=legacy_bibliography,
            bibliography_overflow=bibliography_overflow,
            graph=graph,chart=chart,status_labels=status_labels,
            geography_rows=geography_rows,geography_overflow=geography_overflow,
            format_event_date=format_historical_event_date, canonical_url=canonical_url,
            entity_schema=_public_entity_schema(bundle,canonical_url,historical_groups,parish),
            parish=parish,filtered=filtered or year is not None,
        ))
        response.headers["Cache-Control"]="no-store"
        if filtered or year is not None:
            response.headers["X-Robots-Tag"]="noindex, follow"
        return response


class HistoricalMap(MethodView):
    """Public map of geocoded church/place entities with published evidence."""

    @get_session
    def get(self, db_session):
        from services.geography_observations import public_observations
        from components.models.historical_geography_observation import KINDS, PRECISIONS
        from services.bibliographic_formatter import source_reference
        def year_arg(name):
            raw=request.args.get(name,"").strip()
            if not raw:return None
            try:value=int(raw)
            except ValueError:abort(400)
            if not 1<=value<=9999:abort(400)
            return value
        year_from,year_to=year_arg("year_from"),year_arg("year_to")
        if year_from is not None and year_to is not None and year_from>year_to:abort(400)
        from services.genealogy import public_person,search_people
        from services.service_routes import public_service_route
        person_slug=request.args.get("person","").strip()
        if len(person_slug)>255:abort(404)
        person_query=request.args.get("person_q","").strip()[:100]
        focus_slug=request.args.get("entity","").strip()
        if len(focus_slug)>255 or (focus_slug and person_slug):
            abort(400)
        focus=None
        if focus_slug:
            focus=db_session.query(HistoricalEntity).filter(HistoricalEntity.slug==focus_slug,
                HistoricalEntity.kind.in_(("church","place")),public_entity_has_profile(HistoricalEntity.id)).first()
            if focus is None:
                abort(404)
        person=public_person(db_session,person_slug) if person_slug else None
        if person_slug and person is None:abort(404)
        people=search_people(db_session,person_query) if person_query else ()
        route_entries,route_overflow=public_service_route(db_session,person,year_from,year_to) if person else ([],False)
        filtered=year_from is not None or year_to is not None
        points=[]
        # Legacy canonical points have no dated source. Never project them into a specific historical period.
        for point in ([] if filtered or person or focus else get_public_map_points(db_session)):
            points.append(dict(id=point.entity.id,name=point.entity.canonical_name,kind=point.entity.kind,
                latitude=point.latitude,longitude=point.longitude,label=point.label,precision=point.precision,
                event_count=point.event_count,years=list(point.years),legacy=True,
                url=url_for(public_endpoint_for_kind(point.entity.kind),entity_slug=point.entity.slug)))
        rows,overflow=public_observations(db_session,year_from,year_to,entity_id=focus.id if focus else None) if not person else ([],False)
        from services.map_calibration import public_calibrations,calibration_crop
        calibrations,calibration_overflow=public_calibrations(db_session,[r.id for r,*_ in rows if r.kind=="historical_map"],year_from,year_to)
        overlays=[]
        observations=[]
        boundaries=[]
        for row,entity,citation,article,source in rows:
            ref=source_reference(source,pages=citation.pages)
            period=("Дата неизвестна" if row.start_year is None else str(row.start_year) if row.start_year==row.end_year
                    else f"{row.start_year}–{row.end_year}")
            item=dict(id=f"observation-{row.id}",entity_id=entity.id,name=entity.canonical_name,kind=entity.kind,
                label=row.label,observation_kind=KINDS[row.kind],precision=PRECISIONS[row.precision],period=period,
                source=ref.text,source_url=url_for("public.source_detail",source_id=source.id),
                url=url_for(public_endpoint_for_kind(entity.kind),entity_slug=entity.slug))
            if row.kind=="historical_map":
                item["map_url"]=url_for("public.archive_page_detail",source_id=source.id,page_id=row.map_page_id,
                    revision=row.map_page_revision,sha=row.map_page_sha256)
                item["map_revision"]=row.map_page_revision
                calibration=calibrations.get(row.id)
                if calibration:
                    layer=dict(id=str(calibration.id),label=row.label,period=period,source=ref.text,source_url=item["source_url"],
                        map_url=item["map_url"],bounds=[[calibration.south,calibration.west],[calibration.north,calibration.east]],
                        image_url=url_for("public.historical_map_overlay",calibration_id=calibration.id,version=calibration.version),
                        uncertainty=calibration.uncertainty_m,residual=round(calibration.residual_m,1),basis=calibration.basis,
                        references=[p["reference"] for p in calibration.controls])
                    rect=calibration_crop(calibration)
                    if rect:
                        l,t,r,b=rect
                        layer["crop"]=dict(left=l,top=t,right=r,bottom=b,width=r-l,height=b-t,original_width=calibration.width,original_height=calibration.height)
                    item["overlay"]=layer
                    overlays.append(layer)
            observations.append(item)
            if row.kind=="position":
                points.append(dict(item,latitude=row.latitude,longitude=row.longitude))
            elif row.vertices:
                boundaries.append(dict(item,vertices=row.vertices))
        for entry in route_entries:
            entry["source_links"]=[dict(text=text,url=url_for("public.source_detail",source_id=sid)) for sid,text in entry["sources"]]
            for stop in entry["stops"]:
                stop["url"]=url_for("public.church_detail",entity_slug=stop["slug"])
                stop["geo_links"]=[dict(text=text,url=url_for("public.source_detail",source_id=sid)) for sid,text in stop["geo_sources"]]
                if stop["point"]:
                    points.append(dict(stop["point"],id=f'route-{entry["id"]}-{stop["entity_id"]}',
                        entity_id=stop["entity_id"],name=stop["name"],kind="church",label=entry["title"],
                        observation_kind=stop["role"],period=entry["date"],url=stop["url"],
                        sources=entry["source_links"],geo_sources=stop["geo_links"]))
        response=make_response(render_template(
            "public/map/index.html",title="Историческая карта",nav_categories=get_public_category_tree(db_session),
            points=points,boundaries=boundaries,observations=observations,overflow=overflow,overlays=overlays,calibration_overflow=calibration_overflow,
            year_from=year_from,year_to=year_to,filtered=filtered,person=person,person_query=person_query,people=people,route_entries=route_entries,route_overflow=route_overflow,focus=focus,
            canonical_url=public_url_for("public.historical_map")))
        if filtered or person or person_query or focus:response.headers["X-Robots-Tag"]="noindex, follow"
        # Current source withdrawal is reflected on every request.
        response.headers["Cache-Control"]="no-store"
        return response


class HistoricalMapOverlay(MethodView):
    @get_session
    def get(self,db_session,calibration_id,version):
        from services.map_calibration import public_calibration_bytes
        from views.public.sources.archive import scan_response
        return scan_response(public_calibration_bytes(db_session,calibration_id,version))


class PublicGenealogy(MethodView):
    """Публичное дерево, печать и экспорт на одной текущей проекции."""

    def __init__(self, *, export=False):
        self.export = export

    @get_session
    def get(self, db_session, entity_slug):
        from services.genealogy import (DEFAULT_DEPTH, MAX_DEPTH, STATUS_LABELS,
                                       public_person, public_genealogy, search_people)
        from services.genealogy_gedcom import render_gedcom
        root = public_person(db_session, entity_slug)
        if root is None:
            abort(404)
        depth = request.args.get("depth", DEFAULT_DEPTH, type=int)
        if not 1 <= depth <= MAX_DEPTH:
            abort(400)
        graph = public_genealogy(db_session, root, depth)
        if public_person(db_session, entity_slug) is None:
            abort(404)
        if self.export:
            response = Response(render_gedcom(graph), content_type="application/x-gedcom; charset=utf-8",
                                headers={"Content-Disposition": "attachment; filename=genealogy.ged"})
        else:
            query = request.args.get("q", "")[:100].strip()
            target_slug = request.args.get("target", "")[:255]
            target = public_person(db_session, target_slug) if target_slug else None
            if target_slug and target is None:
                abort(404)
            path = graph.path(target.id) if target is not None else None
            response = make_response(render_template(
                "public/entities/genealogy.html", graph=graph, ancestors=graph.generations(ancestors=True),
                descendants=graph.generations(ancestors=False), chart=graph.tree_layout(), status_labels=STATUS_LABELS,
                max_depth=MAX_DEPTH, query=query, candidates=search_people(db_session, query),
                target=target, path=path, nav_categories=get_public_category_tree(db_session),
                canonical_url=public_url_for("public.person_detail", entity_slug=root.slug),
            ))
        # Разрешения источника/утверждения/персоны могут быть отозваны без
        # пересохранения статьи. Не индексировать производные обходы и поиск.
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Robots-Tag"] = "noindex, follow"
        return response
