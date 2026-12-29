"""Администраторская подготовка электронных копий."""
from flask import abort, flash, redirect, render_template, request, url_for, g
from flask.views import MethodView
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError

from components.decorators.auth import admin_required
from components.decorators.db import get_session
from components.models import ArchiveClassification, ArchiveOCR, ArchivePage, ArchivePageRevision, ResearchSource
from components.models.archive_classification import DOCUMENT_KINDS, HIERARCHY_FIELDS
from services.archive_ocr import normalize_transcription
from services.archive_classification import save_classification, set_document_visibility
from services.admin_audit import stage_activity
from services.archive_pages import add_page, change_page_visibility, scan_bytes, _actor, capture_source_archive_pages, replace_page_scan, revision_bytes, djvu_original
from services.indexnow import notify_public_changes
from services.bibliographic_formatter import safe_reference_url, source_reference
from services.research_sources import get_or_create_source
from views.public.sources.archive import scan_response

PAGE_SIZE = 30


def _pagination(db, count_query):
    number = request.args.get("page", 1, type=int)
    total = db.scalar(count_query)
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    if not 1 <= number <= pages:
        abort(404)
    return number, pages


class ArchiveSourcesAdmin(MethodView):
    @admin_required
    @get_session
    def get(self, current_user, db_session):
        q = request.args.get("q", "").strip()[:200]
        kind = request.args.get("kind", "")
        if kind not in DOCUMENT_KINDS:
            kind = ""
        hierarchy = {key: request.args.get(key, "").strip()[:120] for key in HIERARCHY_FIELDS}
        conditions = []
        if kind:
            conditions.append(ArchiveClassification.kind == kind)
        for key, value in hierarchy.items():
            if value:
                conditions.append(getattr(ArchiveClassification, key) == value)
        if q:
            value = "%" + q + "%"
            conditions.append(or_(ResearchSource.title.ilike(value),
                                  ResearchSource.archive_code.ilike(value),
                                  ResearchSource.publication.ilike(value)))
        query = select(ResearchSource, ArchiveClassification).outerjoin(
            ArchiveClassification, ArchiveClassification.source_id == ResearchSource.id).where(*conditions)
        count = select(func.count(ResearchSource.id)).outerjoin(
            ArchiveClassification, ArchiveClassification.source_id == ResearchSource.id).where(*conditions)
        number, pages = _pagination(db_session, count)
        sources = db_session.execute(query.order_by(ResearchSource.title, ResearchSource.id)
                                     .offset((number - 1) * PAGE_SIZE).limit(PAGE_SIZE)).all()
        counts = dict(db_session.execute(select(ArchivePage.source_id, func.count())
                      .where(ArchivePage.source_id.in_([s.id for s, _ in sources]))
                      .group_by(ArchivePage.source_id)).all()) if sources else {}
        return render_template("admin/settings/archive_sources.html", current_user=current_user,
                               sources=sources, counts=counts, q=q, page=number, pages=pages,
                               kinds=DOCUMENT_KINDS, kind=kind, hierarchy=hierarchy)

    @admin_required
    @get_session
    def post(self, current_user, db_session):
        try:
            values = {key: (request.form.get(key) or "").strip() for key in
                      ("title", "publication", "issue", "archive_code", "url")}
            for key, limit in (("title", 255), ("publication", 255), ("issue", 80),
                               ("archive_code", 160), ("url", 500)):
                if len(values[key]) > limit:
                    raise ValueError("Одно из полей источника превышает допустимую длину.")
            if not values["title"]:
                raise ValueError("Введите название источника.")
            if values["url"] and not safe_reference_url(values["url"]):
                raise ValueError("Введите корректную ссылку HTTP(S).")
            year = request.form.get("publication_year", "").strip()
            if year and (not year.isdecimal() or not 1 <= int(year) <= 9999):
                raise ValueError("Введите корректный год.")
            values["publication_year"] = int(year) if year else None
            actor = _actor(db_session, current_user.id)
            source = get_or_create_source(db_session, values)
            source_id = source.id
            # Точная семантика: подготовлен существующий или новый канонический
            # источник, а не утверждение, что обязательно создана новая запись.
            stage_activity(db_session=db_session, user_id=actor.id, username=actor.username,
                           action="archive.source.prepare", entity_type="research_source",
                           entity_id=source_id, description="Подготовка источника для электронного архива")
            db_session.commit()
            g.admin_audit_recorded = True
        except PermissionError:
            db_session.rollback()
            abort(403)
        except (ValueError, IntegrityError) as exc:
            db_session.rollback()
            flash(str(exc) if isinstance(exc, ValueError) else "Не удалось подготовить источник.", "error")
            return redirect(url_for("admin.archive_sources"))
        return redirect(url_for("admin.archive_source_pages", source_id=source_id))


class ArchiveSourcePagesAdmin(MethodView):
    @admin_required
    @get_session
    def get(self, current_user, db_session, source_id):
        source = db_session.get(ResearchSource, source_id)
        if source is None:
            abort(404)
        q = request.args.get("ocr_q", "").strip()[:200]
        normalized = normalize_transcription(q)
        conditions = [ArchivePage.source_id == source_id]
        if normalized:
            conditions.append(select(ArchiveOCR.page_id).where(
                ArchiveOCR.page_id == ArchivePage.id, ArchiveOCR.revision == ArchivePage.revision,
                ArchiveOCR.scan_sha256 == ArchivePage.sha256, ArchiveOCR.status == "reviewed",
                ArchiveOCR.normalized_text.contains(normalized, autoescape=True)).exists())
        query = select(ArchivePage).where(*conditions)
        number, pages = _pagination(db_session, select(func.count(ArchivePage.id)).where(*conditions))
        rows = db_session.scalars(query.order_by(ArchivePage.position)
                                  .offset((number - 1) * PAGE_SIZE).limit(PAGE_SIZE)).all()
        next_position = (db_session.scalar(select(func.max(ArchivePage.position))
                                          .where(ArchivePage.source_id == source_id)) or 0) + 1
        return render_template("admin/settings/archive_pages.html", current_user=current_user,
                               source=source, reference=source_reference(source).text,
                               rows=rows, page=number, pages=pages, next_position=next_position, ocr_q=q,
                               classification=db_session.get(ArchiveClassification, source_id),
                               kinds=DOCUMENT_KINDS)

    @admin_required
    @get_session
    def post(self, current_user, db_session, source_id):
        try:
            action = request.form.get("action")
            before = capture_source_archive_pages(db_session, source_id) if action in {"publish", "withdraw", "document_publish", "document_withdraw", "replace"} else None
            if action == "upload":
                upload = request.files.get("scan")
                if upload is None:
                    raise ValueError("Выберите изображение скана.")
                add_page(db_session, current_user.id, source_id,
                         locator=request.form.get("locator"),
                         position=request.form.get("position", type=int),
                         stream=upload.stream, djvu_page=_djvu_page())
                changed = True
            elif action == "classify":
                changed = save_classification(db_session, current_user.id, source_id, request.form,
                                              expected_version=request.form.get("version", type=int))
            elif action in {"document_publish", "document_withdraw"}:
                changed = set_document_visibility(db_session, current_user.id, source_id,
                                                  public=action == "document_publish",
                                                  expected_version=request.form.get("version", type=int))
            elif action == "replace":
                upload = request.files.get("scan")
                if upload is None:
                    raise ValueError("Выберите изображение скана.")
                changed = replace_page_scan(db_session, current_user.id, source_id,
                                            request.form.get("page_id", type=int),
                                            expected_revision=request.form.get("revision", type=int),
                                            reason=request.form.get("reason"), stream=upload.stream, djvu_page=_djvu_page())
            elif action in {"publish", "withdraw"}:
                changed = change_page_visibility(db_session, current_user.id, source_id,
                                                 request.form.get("page_id", type=int),
                                                 public=action == "publish",
                                                 expected_revision=request.form.get("revision", type=int))
            else:
                raise ValueError("Неизвестная операция.")
            db_session.commit()
            g.admin_audit_recorded = True
            flash("Изменения сохранены." if changed else "Нет изменений.", "success")
            if changed and before is not None:
                notify_public_changes(db_session, (capture_source_archive_pages, source_id, before))
        except PermissionError:
            db_session.rollback()
            abort(403)
        except (ValueError, IntegrityError) as exc:
            db_session.rollback()
            flash(str(exc) if isinstance(exc, ValueError) else
                  "Конфликт данных. Изменения не сохранены; обновите страницу.", "error")
        return redirect(url_for("admin.archive_source_pages", source_id=source_id))


def _djvu_page():
    value = (request.form.get("djvu_page") or "").strip()
    if not value:
        return None
    if not value.isascii() or not value.isdecimal() or len(value) > 3 or not 1 <= int(value) <= 100:
        raise ValueError("Укажите номер страницы DjVu от 1 до 100.")
    return int(value)


def _original_response(data):
    response = scan_response(("image/vnd.djvu", data) if data is not None else None)
    if data is not None:
        response.headers["Content-Disposition"] = 'attachment; filename="original.djvu"'
    return response


class ArchiveAdminImage(MethodView):
    @admin_required
    @get_session
    def get(self, current_user, db_session, source_id, page_id):
        if request.args.get('original') == '1':
            return _original_response(djvu_original(db_session, source_id, page_id))
        return scan_response(scan_bytes(db_session, source_id, page_id, public=False))


class ArchiveAdminHistory(MethodView):
    @admin_required
    @get_session
    def get(self, current_user, db_session, source_id, page_id):
        current = db_session.scalar(select(ArchivePage).where(
            ArchivePage.id == page_id, ArchivePage.source_id == source_id))
        if current is None:
            abort(404)
        conditions = (ArchivePageRevision.page_id == page_id,)
        number, pages = _pagination(db_session, select(func.count()).select_from(ArchivePageRevision)
                                    .where(*conditions))
        rows = db_session.scalars(select(ArchivePageRevision).where(*conditions)
                                  .order_by(ArchivePageRevision.revision.desc())
                                  .offset((number - 1) * PAGE_SIZE).limit(PAGE_SIZE)).all()
        return render_template("admin/settings/archive_history.html", current_user=current_user,
                               current=current, rows=rows, page=number, pages=pages)


class ArchiveAdminRevisionImage(MethodView):
    @admin_required
    @get_session
    def get(self, current_user, db_session, source_id, page_id, revision):
        if request.args.get('original') == '1':
            return _original_response(djvu_original(db_session, source_id, page_id, revision))
        return scan_response(revision_bytes(db_session, source_id, page_id, revision))
