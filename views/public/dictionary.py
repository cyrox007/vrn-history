from flask import abort, redirect, render_template, request, url_for
from flask.views import MethodView

from components.decorators.db import get_session
from components.models.dictionary import KINDS
from services.dictionary import PAGE_SIZE, public_page, public_entry
from services.public_content import get_public_category_tree
from utils.seo import public_url_for


CATALOG_TITLE = "Энциклопедический словарь"


class DictionaryCatalog(MethodView):
    @get_session
    def get(self, db_session):
        q = request.args.get("q", "").strip()[:100]
        kind = request.args.get("kind", "")
        page = request.args.get("page", 1, type=int)
        if page < 1 or page > 10000:
            abort(404)
        rows, pages = public_page(db_session, q, kind, page)
        if page > max(1, pages):
            abort(404)
        filters = {key: value for key, value in {"q": q, "kind": kind}.items() if value}

        def page_url(number):
            params = dict(filters)
            if number > 1:
                params["page"] = number
            return url_for("public.dictionary_catalog", **params)

        if page == 1 and "page" in request.args:
            return redirect(page_url(1), code=301)

        canonical = public_url_for("public.dictionary_catalog",
                                   **({"page": page} if page > 1 and not filters else {}))
        title = CATALOG_TITLE + (f" — Страница {page}" if page > 1 else "")
        description = "Исторические и церковные понятия с проверенными научными источниками."
        if page > 1:
            description += f" Страница {page}."
        schema = None if filters else {
            "@context": "https://schema.org",
            "@type": "CollectionPage",
            "name": title,
            "description": description,
            "url": canonical,
            "inLanguage": "ru",
            "mainEntity": {"@type": "ItemList", "itemListElement": [
                {"@type": "ListItem", "position": (page - 1) * PAGE_SIZE + index,
                 "name": entry.term, "url": public_url_for("public.dictionary_detail", entry_id=entry.id)}
                for index, (entry, _, _, _) in enumerate(rows, 1)
            ]},
        }
        return render_template("public/dictionary/catalog.html", rows=rows, q=q, kind=kind, kinds=KINDS,
                               page=page, pages=pages, data={"pages": pages, "page": page},
                               page_url=page_url, canonical_url=canonical, noindex=bool(filters),
                               title=title, description=description, source_schema=schema,
                               nav_categories=get_public_category_tree(db_session))


class DictionaryDetail(MethodView):
    @get_session
    def get(self, db_session, entry_id):
        row = public_entry(db_session, entry_id)
        if row is None:
            abort(404)
        entry, citation, article, source = row
        canonical = public_url_for("public.dictionary_detail", entry_id=entry.id)
        # Only the visible confirmed definition and source title/URL.
        # No private citation text, review metadata, or inferred history.
        schema = {
            "@context": "https://schema.org",
            "@type": "WebPage",
            "@id": canonical,
            "name": entry.term,
            "url": canonical,
            "inLanguage": "ru",
            "mainEntity": {"@type": "DefinedTerm", "@id": canonical + "#term",
                           "name": entry.term, "description": entry.definition, "url": canonical,
                           "inDefinedTermSet": {"@type": "DefinedTermSet", "name": CATALOG_TITLE,
                                                "url": public_url_for("public.dictionary_catalog")}},
            "citation": {"@type": "CreativeWork", "name": source.title,
                         "url": public_url_for("public.source_detail", source_id=source.id)},
        }
        return render_template("public/dictionary/detail.html", entry=entry, citation=citation,
                               article=article, source=source, kinds=KINDS, data={"pages": 1, "page": 1},
                               canonical_url=canonical, source_schema=schema,
                               nav_categories=get_public_category_tree(db_session))


def install(app):
    app.add_url_rule("/dictionary/", view_func=DictionaryCatalog.as_view("public.dictionary_catalog"))
    app.add_url_rule("/dictionary/<int:entry_id>/", view_func=DictionaryDetail.as_view("public.dictionary_detail"))
