from celery_app import celery_app
from services.recommendation_service import ArticleRecommendationModel
from services.admin_audit import record_activity
from database import SessionFactory  # ваша глобальная scoped_session
from components.models.article import Article
import logging

logger = logging.getLogger(__name__)


@celery_app.task(bind=True, name='tasks.recommendations.retrain_recommendation_model')
def retrain_recommendation_model(self):
    """
    Фоновая задача: переобучает модель рекомендаций и сохраняет на диск.
    """
    task_id = self.request.id
    logger.info(f"[Task {task_id}] Starting recommendation model retraining...")

    session = SessionFactory()  # обычная сессия, безопасна в фоне
    try:
        articles = (
            session.query(Article)
            .filter(Article.status == 'published')
            .order_by(Article.id)
            .all()
        )
        logger.info(f"[Task {task_id}] Fetched {len(articles)} articles from DB")

        model = ArticleRecommendationModel()
        success = model.fit(articles)

        if success:
            model.save()
            logger.info(f"[Task {task_id}] Model saved to {model.model_path}")
            record_activity(
                user_id=None,
                username="system",
                action="system.recommendations.retrain",
                entity_type="recommendation_model",
                description="Модель рекомендаций успешно переобучена",
                changes={
                    "published_articles": len(articles),
                    "task_id": task_id,
                    "status": "saved",
                },
                db_session=session,
            )
        else:
            logger.warning(f"[Task {task_id}] Not enough published articles for training")
            record_activity(
                user_id=None,
                username="system",
                action="system.recommendations.retrain",
                entity_type="recommendation_model",
                description="Переобучение рекомендаций пропущено: недостаточно данных",
                changes={
                    "published_articles": len(articles),
                    "task_id": task_id,
                    "status": "skipped",
                },
                db_session=session,
            )

    except Exception as e:
        logger.error(
            f"[Task {task_id}] ❌ Critical error in retrain_recommendation_model: {str(e)}",
            exc_info=True,
            extra={
                'task_id': task_id,
                'task_name': self.name,
                'task_module': __name__,
            }
        )
        session.rollback()
        record_activity(
            user_id=None,
            username="system",
            action="system.recommendations.error",
            entity_type="recommendation_model",
            description="Ошибка фонового переобучения рекомендаций",
            changes={
                "task_id": task_id,
                "retry": int(getattr(self.request, "retries", 0) or 0),
                "error": str(e)[:1000],
            },
            db_session=session,
        )
        raise self.retry(exc=e, countdown=60, max_retries=3)

    finally:
        session.close()
