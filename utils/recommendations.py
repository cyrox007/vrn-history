from services.recommendation_service import recommendation_model

def get_article_recommendations(article_id, top_n=5):
    # Загружаем модель, если ещё не загружена
    if not recommendation_model.is_trained:
        if not recommendation_model.load():
            # Если нет сохранённой модели — возвращаем пусто или fallback
            return []
    
    # Получаем рекомендации мгновенно
    similar_ids = recommendation_model.get_similar_articles(article_id, top_n=top_n)
    
    # Далее — загружаем эти статьи из БД (с eager load!)
    from database import db_session
    from components.models.article import Article
    from sqlalchemy.orm import joinedload
    
    if similar_ids:
        return db_session.query(Article).options(
            joinedload(Article.category)
        ).filter(Article.id.in_(similar_ids)).all()
    
    return []