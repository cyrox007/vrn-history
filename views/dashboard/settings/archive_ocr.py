"""OCR никогда не выдаётся через публичные маршруты."""
from flask import abort, flash, g, redirect, render_template, request, url_for
from flask.views import MethodView
from sqlalchemy.exc import IntegrityError

from components.decorators.auth import admin_required
from components.decorators.db import get_session
from components.models import ArchiveOCR
from services.archive_ocr import current_page, request_ocr, review_ocr


class ArchiveOCRAdmin(MethodView):
    @admin_required
    @get_session
    def get(self, current_user, db_session, source_id, page_id):
        page = current_page(db_session, source_id, page_id)
        if page is None:
            abort(404)
        job = db_session.get(ArchiveOCR, (page_id, page.revision))
        return render_template('admin/settings/archive_ocr.html', current_user=current_user, page=page,
                               job=job if job and job.scan_sha256 == page.sha256 else None)

    @admin_required
    @get_session
    def post(self, current_user, db_session, source_id, page_id):
        revision = request.form.get('revision', type=int)
        try:
            action = request.form.get('action')
            if action == 'queue':
                changed = request_ocr(db_session, current_user.id, source_id, page_id, revision)
            elif action == 'review':
                changed = review_ocr(db_session, current_user.id, source_id, page_id, revision,
                                     request.form.get('transcription'))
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
