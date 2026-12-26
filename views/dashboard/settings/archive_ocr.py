"""OCR никогда не выдаётся через публичные маршруты."""
from flask import abort, flash, g, redirect, render_template, request, url_for
from flask.views import MethodView
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from components.decorators.auth import admin_required
from components.decorators.db import get_session
from components.models import ArchiveOCR, ArchiveOCRReview, ArchiveOCRFragment
from services.archive_ocr import current_page, request_ocr, review_ocr
from services.archive_ocr_profiles import PROFILES, PROFILE_ERRORS, default_profile
from services.archive_ocr_fragments import scan_metadata, scan_preview, save_fragment
from views.public.sources.archive import scan_response


def _get_number(name, default):
    value = request.args.get(name, default, type=int)
    if name in request.args and (request.args.get(name, type=int) is None or value < 1):
        abort(404)
    return value


def _form_int(name, optional=False, default=None):
    raw = request.form.get(name)
    if raw is None or raw == '':
        if optional:
            return default
        raise ValueError('Укажите числовые координаты и версию.')
    result = request.form.get(name, type=int)
    if result is None:
        raise ValueError('Некорректное числовое значение.')
    return result


def _paging(db, model, where, number, size=25):
    total = db.scalar(select(func.count()).select_from(model).where(*where))
    pages = max(1,(total+size-1)//size)
    if number < 1 or number > pages:
        abort(404)
    return number,pages


class ArchiveOCRAdmin(MethodView):
    @admin_required
    @get_session
    def get(self, current_user, db_session, source_id, page_id):
        page = current_page(db_session, source_id, page_id)
        if page is None:
            abort(404)
        revision = _get_number('revision', page.revision)
        scan = scan_metadata(db_session,page,revision)
        if scan is None:
            abort(404)
        job = db_session.get(ArchiveOCR, (page_id, revision))
        if job is not None and job.scan_sha256 != scan.sha256:
            abort(404)
        review = None
        versions, fragments = [], []
        history_page=history_pages=fragment_page=fragment_pages=1
        selected = _get_number('version',job.review_version if job else 0)
        if selected:
            review = db_session.get(ArchiveOCRReview, (page_id,revision,selected))
            if review is None:
                abort(404)
            history_filter=(ArchiveOCRReview.page_id==page_id,ArchiveOCRReview.revision==revision)
            history_page,history_pages = _paging(db_session,ArchiveOCRReview,history_filter,_get_number('history_page',1))
            versions = db_session.scalars(select(ArchiveOCRReview).where(*history_filter)
                .order_by(ArchiveOCRReview.review_version.desc()).offset((history_page-1)*25).limit(25)).all()
            fragment_filter=(ArchiveOCRFragment.page_id==page_id,ArchiveOCRFragment.revision==revision,ArchiveOCRFragment.review_version==selected)
            fragment_page,fragment_pages = _paging(db_session,ArchiveOCRFragment,fragment_filter,_get_number('fragment_page',1))
            fragments = db_session.scalars(select(ArchiveOCRFragment).where(*fragment_filter)
                .order_by(ArchiveOCRFragment.id).offset((fragment_page-1)*25).limit(25)).all()
        editable = revision==page.revision and (job is None or selected==job.review_version)
        try:
            preferred = default_profile()
        except ValueError:
            preferred = ''  # configuration error; require a selection rather than guessing
        return render_template('admin/settings/archive_ocr.html', current_user=current_user, page=page, scan=scan,
                               job=job, review=review, versions=versions, fragments=fragments, editable=editable,
                               profiles=PROFILES, profile_errors=PROFILE_ERRORS, default_profile=preferred,
                               history_page=history_page,history_pages=history_pages,
                               fragment_page=fragment_page,fragment_pages=fragment_pages)

    @admin_required
    @get_session
    def post(self, current_user, db_session, source_id, page_id):
        try:
            revision = _form_int('revision')
            action = request.form.get('action')
            if action == 'queue':
                changed = request_ocr(db_session, current_user.id, source_id, page_id, revision,
                                      expected_generation=_form_int('queue_generation',optional=True,default=0),
                                      profile=request.form.get('ocr_profile'))
            elif action == 'review':
                changed = review_ocr(db_session, current_user.id, source_id, page_id, revision,
                                     request.form.get('transcription'), expected_version=_form_int('review_version',optional=True,default=0),
                                     reason=request.form.get('reason'))
            elif action == 'manual_review':
                changed = review_ocr(db_session, current_user.id, source_id, page_id, revision,
                                     request.form.get('transcription'), expected_version=_form_int('review_version'),
                                     reason=request.form.get('reason'), manual=True, expected_generation=_form_int('queue_generation'))
            elif action == 'fragment':
                changed = save_fragment(db_session,current_user.id,source_id,page_id,revision,_form_int('review_version'),
                    **{key:_form_int(key) for key in ('x','y','width','height')},quote=request.form.get('quote'),
                    start=_form_int('start',optional=True),occurrence=_form_int('occurrence',optional=True))
            else:
                raise ValueError('Неизвестная операция.')
            db_session.commit()
            g.admin_audit_recorded = True
            flash('Изменения сохранены.' if changed else 'Нет изменений.', 'success')
        except PermissionError:
            db_session.rollback()
            abort(403)
        except (ValueError, IntegrityError) as exc:
            db_session.rollback()
            flash(str(exc) if isinstance(exc, ValueError) else 'Конфликт данных. Обновите страницу.', 'error')
        return redirect(url_for('admin.archive_ocr', source_id=source_id, page_id=page_id))


class ArchiveOCRPreview(MethodView):
    @admin_required
    @get_session
    def get(self, current_user, db_session, source_id, page_id, revision):
        try:
            preview = scan_preview(db_session,source_id,page_id,revision)
        except (OSError,ValueError):
            abort(404)
        return scan_response(('image/jpeg',preview.getvalue()) if preview else None)
