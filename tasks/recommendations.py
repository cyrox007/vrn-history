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
    logger.info("Starting recommendation model retraining...")
    
    session = SessionFactory()  # ← обычная сессия, безопасна в фоне
    try:
        articles = session.query(Article).all()
        logger.info(f"Fetched {len(articles)} articles from DB")

        model = ArticleRecommendationModel()
        success = model.fit(articles)
        
        if success:
            model.save()
            logger.info("Recommendation model successfully retrained and saved.")
        else:
            logger.warning("Model training failed or not enough data.")
            
    except Exception as e:
        logger.error(f"Error in retrain_recommendation_model: {e}", exc_info=True)
        session.rollback()
        raise self.retry(exc=e, countdown=60, max_retries=3)
        
    finally:
        session.close()  # ← закрываем обычную сессию