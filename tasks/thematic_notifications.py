"""Default-off thematic preparation and tightly scoped SMTP pilot."""
import os
from celery_app import celery_app


@celery_app.task(name='research.thematic.prepare')
def prepare_thematic_email():
    if os.getenv('THEMATIC_EMAIL_PREPARE_ENABLED','').lower()!='true':
        return {'state':'disabled','created':0}
    from database import SessionFactory
    from services.thematic_notifications import prepare_batch
    with SessionFactory() as db:
        created=prepare_batch(db);db.commit();return {'state':'prepared_only','created':created}


@celery_app.task(name='research.thematic.prepare_telegram')
def prepare_thematic_telegram():
    if not all(os.getenv(key,'').lower()=='true' for key in ('THEMATIC_TELEGRAM_ENABLED','THEMATIC_TELEGRAM_PREPARE_ENABLED')):
        return {'state':'disabled','created':0}
    from database import SessionFactory
    from services.thematic_notifications import prepare_batch
    with SessionFactory() as db:
        created=prepare_batch(db,channel='telegram');db.commit()
        return {'state':'prepared_only','created':created}


def _run_thematic_smtp_pilot(*, automatic):
    """Prepare only the explicitly configured account, then attempt one delivery.

    A worker interruption after the durable claim leaves sending for manual
    reconciliation. No autoretry, no full-mailbox dispatch, no PII in results.
    """
    from services.thematic_smtp import SMTPPilot, SMTPOutcome, pilot_enabled, pilot_schedule_enabled, send_pilot_mail
    if not pilot_enabled() or (automatic and not pilot_schedule_enabled()):
        return {'state':'disabled','created':0}
    from services.system_mail import (admin_mode_enabled, active_config, row_values,
                                      transport_factories)
    from components.models import SystemMailSettings
    managed=admin_mode_enabled()
    # Preserve the old environment-only validation, without touching the DB
    # when legacy configuration was invalid. A previously saved managed row
    # must never fall back to legacy credentials after disabling the runtime gate.
    if not managed:
        try:config=SMTPPilot.from_env()
        except ValueError:return {'state':'invalid_configuration','created':0}
    from database import SessionFactory
    from services.thematic_notifications import prepare_batch, dispatch_one
    outcome=None
    factories=None
    with SessionFactory() as db:
        settings=db.get(SystemMailSettings,1)
        if settings is None:return {'state':'invalid_configuration','created':0}
        if not managed and settings.revision>0:
            return {'state':'system_mail_disabled','created':0}
        if managed:
            if not settings.enabled:return {'state':'system_mail_disabled','created':0}
            try:
                connection=active_config(row_values(settings))
                config=SMTPPilot.from_env(transport=connection)
                factories=transport_factories(connection)
            except ValueError:
                return {'state':'invalid_configuration','created':0}
        revision=settings.revision

        def before_transport():
            # A change/disable after preparation cannot send with stale
            # settings. Hold the singleton lock only for the already bounded
            # attempt, alongside the pilot's existing consent/recipient locks.
            latest=db.get(SystemMailSettings,1,with_for_update=True,populate_existing=True)
            return bool(latest is not None and latest.revision==revision and admin_mode_enabled()==managed
                        and (not managed or latest.enabled) and pilot_enabled()
                        and (not automatic or pilot_schedule_enabled()))

        def transport(*,recipient,subject,article_slug,title,delivery_id):
            nonlocal outcome
            options={'smtp_ssl':factories[0],'smtp':factories[1]} if factories else {}
            outcome=send_pilot_mail(config,recipient=recipient,article_slug=article_slug,
                                    title=title,delivery_id=delivery_id,**options)
            return outcome is SMTPOutcome.ACCEPTED

        created=prepare_batch(db,owner_id=config.owner_id,recipient_allowed=config.recipient_allowed)
        db.commit()
        state=dispatch_one(db,transport,owner_id=config.owner_id,recipient_allowed=config.recipient_allowed,
                           before_transport=before_transport)
        result={'state':state or 'idle','created':created}
        if outcome is not None:result['smtp_outcome']=outcome.value
        return result


@celery_app.task(name='research.thematic.smtp_pilot', soft_time_limit=25, time_limit=30, max_retries=0)
def thematic_smtp_pilot():
    return _run_thematic_smtp_pilot(automatic=False)


@celery_app.task(name='research.thematic.smtp_pilot_scheduled', soft_time_limit=25, time_limit=30, max_retries=0)
def thematic_smtp_pilot_scheduled():
    # A queued Beat invocation is not a manual pilot. Consult the current
    # worker environment even if the task was queued before disabling schedule.
    return _run_thematic_smtp_pilot(automatic=True)
