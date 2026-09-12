from celery_app import celery_app
from services.recommendation_service import ArticleRecommendationModel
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
    
    session = SessionFactory()  # ← обычная сессия, безопасна в фоне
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
        else:
            logger.warning(f"[Task {task_id}] Not enough published articles for training")
            
    except Exception as e:
        logger.error(
            f"[Task {task_id}] ❌ Critical error in retrain_recommendation_model: {str(e)}",
            exc_info=True,  # ← это добавит полный traceback
            extra={
                'task_id': task_id,
                'task_name': self.name,
                'task_module': __name__,
            }
        )
        session.rollback()
        raise self.retry(exc=e, countdown=60, max_retries=3)
        
    finally:
        session.close()  # ← закрываем обычную сессию
