from flask import abort, redirect, render_template, request, url_for
from flask.views import MethodView

from components.decorators.db import get_session
from services.public_content import get_public_category_tree
from services.public_sources import get_public_sources, get_public_source
from utils.seo import article_public_url, public_url_for, public_description_text
from views.public import scientific_export


CATALOG_PAGE_SIZE = 24
TYPES = {"archive": "Архивный документ", "publication": "Печатное издание",
         "web": "Электронный ресурс", "other": "Прочее"}


def _page():
    page = request.args.get("page", 1, type=int)
    if page < 1:
        abort(404)
    return page


class SourceCatalog(MethodView):
    @get_session
    def get(self, db_session):
        page = _page()
        query = request.args.get("q", "").strip()[:200]
        source_type = request.args.get("type", "")
        source_type = source_type if source_type in TYPES else ""
        year = request.args.get("year", type=int)
        year = year if year is not None and 1 <= year <= 9999 else None
        digital_choice = request.args.get("digital", "")
        digital = {"yes": True, "no": False}.get(digital_choice)
        data = get_public_sources(db_session, page=page, q=query, source_type=source_type,
                                  year=year, digital=digital, per_page=CATALOG_PAGE_SIZE)
        if page > max(1, data["pages"]):
            abort(404)
        filters = {k: v for k, v in {"q": query, "type": source_type, "year": year,
                                     "digital": digital_choice if digital is not None else ""}.items() if v}
        def page_url(number):
            params = dict(filters)
            if number > 1:
                params["page"] = number
            return url_for("public.source_catalog", **params)
        if page == 1 and "page" in request.args:
            return redirect(page_url(1), code=301)
        canonical_url = public_url_for("public.source_catalog",
                                       **({"page": page} if page > 1 and not filters else {}))
        schema = None if filters else {"@context": "https://schema.org", "@type": "CollectionPage",
            "name": "Исторические источники", "url": canonical_url, "inLanguage": "ru",
            "mainEntity": {"@type": "ItemList", "numberOfItems": data["total"],
                "itemListElement": [{"@type": "ListItem", "position": (page - 1) * CATALOG_PAGE_SIZE + index,
                                     "name": source["reference"] or source["title"],
                                     "url": public_url_for("public.source_detail", source_id=source["id"])}
                                    for index, source in enumerate(data["items"], 1)]}}
        return render_template("public/sources/catalog.html", data=data, filters=filters,
                               types=TYPES, page_url=page_url, noindex=bool(filters),
                               canonical_url=canonical_url, source_schema=schema,
                               nav_categories=get_public_category_tree(db_session))


class SourceDetail(MethodView):
    @get_session
    def get(self, db_session, source_id):
        page = _page()
        data = get_public_source(db_session, source_id, page=page)
        if data is None or page > max(1, data["pages"]):
            abort(404)
        def page_url(number):
            return url_for("public.source_detail", source_id=source_id,
                           **({"page": number} if number > 1 else {}))
        if page == 1 and "page" in request.args:
            return redirect(page_url(1), code=301)
        canonical_url = public_url_for("public.source_detail", source_id=source_id,
                                       **({"page": page} if page > 1 else {}))
        source = data["source"]
        schema = {"@context": "https://schema.org", "@type": "CreativeWork",
                  "@id": public_url_for("public.source_detail", source_id=source_id)+"#source",
                  "url": public_url_for("public.source_detail", source_id=source_id),
                  "name": source["title"], "description": public_description_text(source["reference"]) or public_description_text(source["title"]),
                  "mainEntityOfPage": {"@type": "WebPage", "@id": canonical_url}}
        if source["archive_code"]:
            schema["identifier"] = source["archive_code"]
        if data["items"]:
            schema["subjectOf"] = [{"@type": "Article", "name": article["title"],
                                     "url": article_public_url(article)} for article in data["items"]]
        return render_template("public/sources/detail.html", data=data, types=TYPES, page_url=page_url,
                               canonical_url=canonical_url, source_schema=schema,
                               nav_categories=get_public_category_tree(db_session))


def install(app):
    from views.public.sources import archive
    archive.install(app)
    app.add_url_rule(
        "/sources/<int:source_id>/export/<kind>",
        view_func=scientific_export.SourceExport.as_view("public.source_export"),
    )
    app.add_url_rule("/sources/", view_func=SourceCatalog.as_view("public.source_catalog"))
    app.add_url_rule("/sources/<int:source_id>/", view_func=SourceDetail.as_view("public.source_detail"))
