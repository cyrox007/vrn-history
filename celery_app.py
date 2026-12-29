import os

from celery import Celery
from celery.schedules import crontab

# Один Redis может обслуживать несколько приложений на сервере, поэтому Celery
# VRN History обязан использовать собственные очередь и пространство ключей.
redis_url = os.getenv("REDIS_URL", "redis://localhost:6379/0")
celery_queue_name = os.getenv("CELERY_QUEUE_NAME", "vrn-history.celery").strip()
celery_redis_key_prefix = os.getenv(
    "CELERY_REDIS_KEY_PREFIX", "vrn-history:celery:"
).strip()

if not celery_queue_name:
    raise RuntimeError("CELERY_QUEUE_NAME не может быть пустым")
if not celery_redis_key_prefix:
    raise RuntimeError("CELERY_REDIS_KEY_PREFIX не может быть пустым")

celery_app = Celery(
    "vrn_history",
    broker=redis_url,
    backend=redis_url,
    include=["tasks.recommendations", "tasks.archive_ocr", "tasks.thematic_notifications"],
)

celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="Europe/Moscow",
    enable_utc=False,
    # Не используем общую очередь Celery `celery`: иначе worker другого проекта
    # на том же Redis способен забрать и отбросить задачу VRN History.
    task_default_queue=celery_queue_name,
    task_default_exchange=celery_queue_name,
    task_default_routing_key=celery_queue_name,
    task_routes={"*": {"queue": celery_queue_name, "routing_key": celery_queue_name}},
    # Префиксуем служебные ключи брокера и backend результатов, чтобы Redis DB
    # можно было безопасно разделять с другими приложениями.
    broker_transport_options={"global_keyprefix": celery_redis_key_prefix},
    result_backend_transport_options={"global_keyprefix": celery_redis_key_prefix},
)

@celery_app.task(name="search.reconcile_index")
def reconcile_search_index():
    from database import SessionFactory
    from components.models import Article
    from utils.search import ensure_index

    with SessionFactory() as session:
        return ensure_index(session, Article)


celery_app.conf.beat_schedule = {
    "archive-ocr-bounded": {
        "task": "archive.ocr.process_one",
        "schedule": crontab(minute="*/1"),
    },
    "reconcile-search-index-every-10-minutes": {
        "task": "search.reconcile_index",
        "schedule": crontab(minute="*/10"),
    },
    "retrain-recommendation-model-every-6-hours": {
        "task": "tasks.recommendations.retrain_recommendation_model",
        "schedule": crontab(minute=0, hour="*/6"),
        "options": {
            "queue": celery_queue_name,
            "routing_key": celery_queue_name,
        },
    },
}



# Manual pilot and scheduled pilot are separate explicit approvals. Do not
# schedule even a controlled recipient if the complete configuration is absent.
from services.thematic_smtp import SMTPPilot, pilot_schedule_enabled
if pilot_schedule_enabled():
    try:
        SMTPPilot.from_env()
    except ValueError:
        pass
    else:
        celery_app.conf.beat_schedule["thematic-smtp-controlled-pilot"] = {
            "task": "research.thematic.smtp_pilot_scheduled",
            "schedule": crontab(minute="*/10"),
        }
