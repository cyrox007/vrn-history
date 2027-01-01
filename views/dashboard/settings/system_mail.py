"""Administrative settings for the shared SMTP transport, never credentials."""
from datetime import datetime, timedelta, timezone

from flask import abort, flash, redirect, render_template, request, session, url_for
from flask.views import MethodView
from sqlalchemy import select

from components.decorators.auth import admin_required
from components.decorators.db import get_session
from components.models import SystemMailSettings, User
from services.admin_audit import stage_activity
from services.system_mail import (MailConfigError, active_config, row_values,
                                  runtime_status, send_test_mail, test_recipient, validate_values)
from services.thematic_smtp import SMTPOutcome


class SystemMailSettingsView(MethodView):
    @admin_required
    @get_session
    def get(self, current_user, db_session):
        row = db_session.get(SystemMailSettings, 1)
        if row is None:
            abort(503)
        return self._render(current_user, row)

    @admin_required
    @get_session
    def post(self, current_user, db_session):
        action = self._single('action')
        expected = self._revision(self._single('revision'))
        if action == 'save':
            allowed = {'csrf_token', 'action', 'revision', 'enabled', 'host', 'port', 'security', 'sender'}
        elif action == 'test':
            allowed = {'csrf_token', 'action', 'revision', 'confirm_test'}
        else:
            abort(400)
        if set(request.form) - allowed or any(len(request.form.getlist(name)) != 1 for name in request.form):
            abort(400)
        row = db_session.scalar(select(SystemMailSettings).where(SystemMailSettings.id == 1)
                                .with_for_update().execution_options(populate_existing=True))
        if row is None:
            abort(503)
        if row.revision != expected:
            return self._render(current_user, row, 'Настройки уже изменились. Проверьте текущую версию.', 409)
        if action == 'save':
            return self._save(current_user, db_session, row)
        return self._test(current_user, db_session, row)

    @staticmethod
    def _single(name):
        values = request.form.getlist(name)
        if len(values) != 1:
            abort(400)
        return values[0]

    @staticmethod
    def _revision(raw):
        if not raw.isascii() or not raw.isdecimal() or len(raw) > 10 or int(raw) > 2147483647:
            abort(400)
        return int(raw)

    @staticmethod
    def _audit(db, actor, action, changes):
        stage_activity(db_session=db, user_id=actor[0], username=actor[1],
                       action=action, entity_type='settings', entity_id=1,
                       description='Настройки системной почты', changes=changes,
                       ip_address=request.remote_addr)

    def _save(self, current_user, db, row):
        enabled = request.form.get('enabled', '')
        if enabled not in ('', '1'):
            abort(400)
        try:
            values = validate_values(enabled=enabled == '1', **{
                name: self._single(name) for name in ('host', 'port', 'security', 'sender')})
            if values['enabled']:
                active_config(values)  # checks runtime prerequisites only; no DNS/connect
        except MailConfigError as exc:
            return self._render(current_user, row, str(exc), 400)
        changes = [name for name, value in values.items() if getattr(row, name) != value]
        # Even an explicit first save of the default OFF form opts out of
        # legacy mail; presenting disabled while retaining the legacy pilot
        # after a save would be surprising. Later identical saves are no-ops.
        first_save = row.revision == 0
        if changes or first_save:
            if row.revision >= 2147483647:
                abort(409)
            for name in changes:
                setattr(row, name, values[name])
            row.revision += 1
            self._audit(db, (current_user.id, current_user.username), 'settings.system_mail.update',
                        {'revision': row.revision, 'enabled': row.enabled, 'changed_fields': changes,
                         'entered_managed_mode': first_save})
            db.commit()
        flash('Настройки системной почты сохранены.', 'success')
        return redirect(url_for('admin.system_mail'))

    def _test(self, current_user, db, row):
        if self._single('confirm_test') != '1':
            abort(400)
        try:
            config = active_config(row_values(row))
            recipient = test_recipient(current_user.email)
        except MailConfigError as exc:
            return self._render(current_user, row, str(exc), 400)
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        if row.last_test_at and row.last_test_at > now - timedelta(seconds=60):
            return self._render(current_user, row, 'Повторить проверку можно через минуту.', 429)
        # Reserve one attempt and audit it durably before any external traffic.
        actor = (current_user.id, current_user.username)
        revision = row.revision
        row.last_test_at = now
        self._audit(db, actor, 'settings.system_mail.test', {'revision': revision, 'state': 'started'})
        db.commit()
        # Recheck the saved version and hold the row lock during this single
        # bounded attempt. A concurrent disable wins before an unsent attempt.
        admin = db.get(User, actor[0], with_for_update=True, populate_existing=True)
        current = db.get(SystemMailSettings, 1, with_for_update=True, populate_existing=True)
        outcome = SMTPOutcome.UNKNOWN
        try:
            if (admin is not None and admin.is_admin and admin.has_access
                    and admin.session_version == session.get('session_version', 0) and current is not None
                    and current.revision == revision and current.enabled):
                config = active_config(row_values(current))
                recipient = test_recipient(admin.email)
                outcome = send_test_mail(config, recipient)
        except Exception:
            # Never log SMTP replies, credentials or exception payloads. An
            # uncertain result is not automatically repeated.
            outcome = SMTPOutcome.UNKNOWN
        self._audit(db, actor, 'settings.system_mail.test_result', {'revision': revision, 'outcome': outcome.value})
        db.commit()
        messages = {
            SMTPOutcome.ACCEPTED: 'SMTP-сервер принял контрольное письмо. Это не подтверждает доставку в почтовый ящик.',
            SMTPOutcome.REJECTED_TRANSIENT: 'SMTP-сервер временно отклонил контрольное письмо.',
            SMTPOutcome.REJECTED_PERMANENT: 'SMTP-сервер отклонил контрольное письмо.',
            SMTPOutcome.UNKNOWN: 'Результат проверки не подтверждён. Автоматического повтора нет.',
        }
        flash(messages[outcome], 'success' if outcome is SMTPOutcome.ACCEPTED else 'error')
        return redirect(url_for('admin.system_mail'))

    @staticmethod
    def _render(current_user, row, error=None, status=200):
        values = row_values(row)
        runtime = runtime_status(current_user.email)
        try:
            active_config(values)
            test_available = runtime['test_allowed']
        except MailConfigError:
            test_available = False
        return render_template('admin/settings/system_mail.html', current_user=current_user,
                               form=values, revision=row.revision, runtime=runtime,
                               test_available=test_available, error=error), status
