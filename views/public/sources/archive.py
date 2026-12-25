"""Просмотр явно разрешённых сканов доступной архивной карточки."""
from flask import abort, make_response, render_template, request, Response, url_for
from flask.views import MethodView
from sqlalchemy import func, select

from components.decorators.db import get_session
from components.models import ArchivePage, ResearchSource
from services.archive_pages import page_metadata, public_page_filter, scan_bytes
from services.public_content import get_public_category_tree
from services.public_sources import public_catalog_source_query
from services.bibliographic_formatter import source_reference
from utils.seo import public_url_for

PAGE_SIZE = 30

def exact_scan_args():
    if "revision" not in request.args and "sha" not in request.args:return {}
    revision=request.args.get("revision",type=int);sha=request.args.get("sha","")
    if revision is None or not 1<=revision<=2147483647 or len(sha)!=64 or any(c not in "0123456789abcdef" for c in sha):abort(404)
    return dict(revision=revision,sha=sha)


def scan_response(row):
    if row is None:
        response = Response(status=404)
    else:
        media_type, data = row
        response = Response(data, mimetype=media_type)
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


def archive_html(template, **context):
    response = make_response(render_template(template, **context))
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Robots-Tag"] = "noindex, follow"
    return response


class ArchivePageList(MethodView):
    @get_session
    def get(self, db_session, source_id):
        source = db_session.scalar(select(ResearchSource).where(
            ResearchSource.id == source_id,
            ResearchSource.id.in_(public_catalog_source_query({source_id}))))
        if source is None:
            abort(404)
        number = request.args.get("page", 1, type=int)
        conditions = (ArchivePage.source_id == source_id, public_page_filter({source_id}))
        query = select(ArchivePage).where(*conditions)
        total = db_session.scalar(select(func.count(ArchivePage.id)).where(*conditions))
        pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
        if number < 1 or number > pages:
            abort(404)
        rows = db_session.scalars(query.order_by(ArchivePage.position)
                                  .offset((number - 1) * PAGE_SIZE).limit(PAGE_SIZE)).all()
        def page_url(value):
            return url_for("public.archive_page_list", source_id=source_id,
                           **({"page": value} if value > 1 else {}))
        return archive_html("public/sources/archive_list.html", source=source,
                            reference=source_reference(source).text, rows=rows,
                            data={"source": {"id": source_id}, "pages": pages, "page": number},
                            page=number, pages=pages, page_url=page_url,
                            canonical_url=public_url_for("public.archive_page_list", source_id=source_id,
                                                        **({"page": number} if number > 1 else {})),
                            nav_categories=get_public_category_tree(db_session))


class ArchivePageDetail(MethodView):
    @get_session
    def get(self, db_session, source_id, page_id):
        exact=exact_scan_args()
        page = page_metadata(db_session, source_id, page_id,**exact)
        if page is None:
            abort(404)
        return archive_html("public/sources/archive_detail.html", page=page, source=page.source,
                            reference=source_reference(page.source).text, exact=exact, data={"source": {"id": source_id}, "pages": 1},
                            canonical_url=public_url_for("public.archive_page_detail",
                                                         source_id=source_id, page_id=page_id),
                            nav_categories=get_public_category_tree(db_session))


class ArchivePageImage(MethodView):
    @get_session
    def get(self, db_session, source_id, page_id):
        return scan_response(scan_bytes(db_session, source_id, page_id,**exact_scan_args()))


def install(app):
    @app.after_request
    def prevent_archive_cache(response):
        if (request.endpoint or "").startswith("public.archive_page_"):
            response.headers["Cache-Control"] = "private, no-store"
            response.headers.setdefault("X-Robots-Tag", "noindex, nofollow")
        return response

    app.add_url_rule("/sources/<int:source_id>/pages/",
                     view_func=ArchivePageList.as_view("public.archive_page_list"))
    app.add_url_rule("/sources/<int:source_id>/pages/<int:page_id>/",
                     view_func=ArchivePageDetail.as_view("public.archive_page_detail"))
    app.add_url_rule("/sources/<int:source_id>/pages/<int:page_id>/image",
                     view_func=ArchivePageImage.as_view("public.archive_page_image"))
