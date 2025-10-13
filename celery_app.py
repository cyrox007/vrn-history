import os
from celery import Celery
from celery.schedules import crontab

# Используем тот же REDIS_URL, что и для кэша
redis_url = os.getenv('REDIS_URL', 'redis://localhost:6379/0')

celery_app = Celery(
    'vrn_history',
    broker=redis_url,
    backend=redis_url,
    include=['tasks.recommendations']  # где лежат задачи
)

# Настройки (опционально)
celery_app.conf.update(
    task_serializer='json',
    accept_content=['json'],
    result_serializer='json',
    timezone='Europe/Moscow',
    enable_utc=False,
)

celery_app.conf.beat_schedule = {
    'retrain-recommendation-model-every-6-hours': {
        'task': 'tasks.recommendations.retrain_recommendation_model',
        'schedule': crontab(minute=0, hour='*/6'),  # каждые 6 часов
    },
}