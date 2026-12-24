"""Read-only downloads built from the same public snapshots as the pages."""
from io import BytesIO
import os
from threading import BoundedSemaphore
import unicodedata

from flask import abort, current_app, make_response, send_file, url_for
from flask.views import MethodView

from components.decorators.db import get_session
from services.citation_templates import active_pattern
from services.document_export import render_docx, render_pdf
from services.public_content import get_public_article
from services.public_sources import get_public_source
from services.scientific_export import (
    article_bibliography_export, prepare_article_export, public_source_bibliography_export,
)
from utils.seo import article_public_url


MIME = {
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "pdf": "application/pdf",
    "bib": "application/x-bibtex; charset=utf-8",
    "ris": "application/x-research-info-systems; charset=utf-8",
}
ARTICLE_FORMATS = {"docx", "pdf", "cite.bib", "cite.ris", "sources.bib", "sources.ris"}
MAX_BYTES = 20 * 1024 * 1024
DOCUMENT_SLOTS = BoundedSemaphore(2)


def _filename(title, identity, ext):
    safe = "".join(c if c.isalnum() or c in " _-" else " "
                   for c in unicodedata.normalize("NFC", title or ""))
    safe = "-".join(safe.split())[:72].strip("-_")
    return f"{safe + '-' if safe else ''}{identity}.{ext}"


def _private(response):
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    return response


def _error(text, status):
    response = _private(make_response(text, status))
    response.headers["Content-Type"] = "text/plain; charset=utf-8"
    if status == 503:
        response.headers["Retry-After"] = "10"
    return response


def _file(payload, name, ext):
    if len(payload) > MAX_BYTES:
        return _error("Не удалось сформировать файл: превышен допустимый размер.", 422)
    return _private(send_file(
        BytesIO(payload), mimetype=MIME[ext], as_attachment=True,
        download_name=name, conditional=False, etag=False, max_age=0,
    ))


class ArticleExport(MethodView):
    @get_session
    def get(self, db_session, article_slug, kind):
        if kind not in ARTICLE_FORMATS:
            abort(404)
        ext = kind.rsplit(".", 1)[-1]
        heavy = ext in {"docx", "pdf"}
        # Не загружаем основной пул генерацией, даже при ошибке маршрута прокси.
        default_role = "local" if current_app.testing or current_app.debug else "web"
        role = os.environ.get("SCIENTIFIC_EXPORT_ROLE", default_role)
        if heavy and role not in {"export", "local"}:
            return _error("Скачивание документа временно недоступно. Повторите попытку позже.", 503)
        article = get_public_article(db_session, article_slug)
        if article is None:
            abort(404)
        if heavy and not DOCUMENT_SLOTS.acquire(blocking=False):
            return _error("Сейчас формируются другие документы. Повторите попытку через несколько секунд.", 503)
        try:
            cover_url = (url_for("article_preview_media", filename=article.preview_image)
                         if heavy and article.preview_image else None)
            prepared = prepare_article_export(
                article, article_public_url(article), cover_url=cover_url, include_content=heavy,
                citation_pattern=active_pattern(db_session) if heavy else None,
            )
            if heavy:
                payload = render_docx(prepared) if ext == "docx" else render_pdf(prepared)
            else:
                payload = article_bibliography_export(prepared, ext, sources=kind.startswith("sources."))
            identity = f"article-{article.id}" + ("-sources" if kind.startswith("sources.") else "")
            return _file(payload, _filename(article.title, identity, ext), ext)
        except (ValueError, TimeoutError):
            return _error("Не удалось сформировать файл в пределах допустимого размера или времени.", 422)
        except RuntimeError:
            current_app.logger.exception("Ошибка формирования публичного документа: формат %s", ext)
            return _error("Не удалось сформировать файл. Попробуйте скачать его позже.", 503)
        finally:
            if heavy:
                DOCUMENT_SLOTS.release()


class SourceExport(MethodView):
    @get_session
    def get(self, db_session, source_id, kind):
        if kind not in {"bib", "ris"}:
            abort(404)
        detail = get_public_source(db_session, source_id, per_page=1)
        if detail is None:
            abort(404)
        source = detail["source"]
        try:
            payload = public_source_bibliography_export(source, kind)
            return _file(payload, _filename(source["title"], f"source-{source_id}", kind), kind)
        except (ValueError, TimeoutError):
            return _error("Не удалось сформировать файл в пределах допустимого размера или времени.", 422)
