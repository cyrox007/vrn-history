"""Disabled-by-default preparation task. No production transport is registered."""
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
