# services/recommendation_service.py
import joblib
from scipy.sparse import issparse
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity
import os
import tempfile
from datetime import datetime, timedelta
import logging

from setting import config

logger = logging.getLogger(__name__)

class ArticleRecommendationModel:
    def __init__(self, model_path='data/recommendation_model.joblib'):
        russian_stop_words = [
            'и', 'в', 'во', 'не', 'что', 'он', 'на', 'я', 'с', 'со', 'как', 'а', 'то',
            'все', 'она', 'так', 'его', 'но', 'да', 'ты', 'к', 'у', 'же', 'вы', 'за',
            'бы', 'по', 'только', 'ее', 'мне', 'было', 'вот', 'от', 'меня', 'еще',
            'нет', 'о', 'из', 'ему', 'теперь', 'когда', 'даже', 'ну', 'вдруг', 'ли',
            'если', 'уже', 'или', 'ни', 'быть', 'был', 'него', 'до', 'вас', 'нибудь',
            'опять', 'уж', 'вам', 'сказал', 'ведь', 'там', 'потом', 'себя', 'ничего',
            'ей', 'может', 'они', 'тут', 'где', 'есть', 'надо', 'ней', 'для', 'мы',
            'тебя', 'их', 'чем', 'была', 'сам', 'чтоб', 'без', 'будто', 'человек',
            'чего', 'раз', 'тоже', 'себе', 'под', 'жизнь', 'будет', 'ж', 'тогда',
            'кто', 'этот', 'говорил', 'того', 'потому', 'этого', 'какой', 'совсем',
            'ним', 'здесь', 'этом', 'один', 'почти', 'мой', 'тем', 'чтобы', 'нее',
            'сейчас', 'были', 'куда', 'зачем', 'сказать', 'всех', 'никогда', 'сегодня',
            'можно', 'при', 'наконец', 'два', 'об', 'другой', 'хоть', 'после', 'над',
            'больше', 'тот', 'через', 'эти', 'нас', 'про', 'всего', 'них', 'какая',
            'много', 'разве', 'три', 'эту', 'моя', 'впрочем', 'хорошо', 'свою', 'этой',
            'перед', 'иногда', 'лучше', 'чуть', 'том', 'нельзя', 'такой', 'им', 'более',
            'всегда', 'конечно', 'всю', 'между'
        ]
        self.model_path = os.path.join(config.BASE_DIR, model_path)
        self.vectorizer = TfidfVectorizer(
            ngram_range=(1, 2),
            stop_words=russian_stop_words,
            min_df=2,
            max_features=5000,
            max_df=0.8
        )
        self.tfidf_matrix = None
        self.article_ids = []
        self.article_data = {}  # id -> {title, content, category_id, status}
        self.last_updated = None
        self.is_trained = False
        
    def fit(self, articles):
        """Обучение модели на списке статей"""
        if not articles:
            logger.warning("No articles provided for training")
            return False
            
        # Подготавливаем данные
        texts = []
        self.article_ids = []
        self.article_data = {}
        
        for article in articles:
            if article.status != 'published':
                continue
                
            # Комбинируем заголовок и контент для лучшей схожести
            text = f"{article.title} {article.content or ''}"
            texts.append(self._preprocess_text(text))
            self.article_ids.append(article.id)
            self.article_data[article.id] = {
                'title': article.title,
                'category_id': article.category_id,
                'status': article.status
            }
        
        if len(texts) < 2:
            logger.warning("Not enough published articles for recommendations")
            return False
            
        # Обучаем TF-IDF
        self.tfidf_matrix = self.vectorizer.fit_transform(texts)
        self.last_updated = datetime.now()
        self.is_trained = True
        
        logger.info(f"Model trained on {len(self.article_ids)} articles")
        return True
    
    def get_similar_articles(self, article_id, top_n=5, category_weight=1.5):
        """Получить похожие статьи для конкретной статьи"""
        if not self.is_trained or article_id not in self.article_ids:
            return []
        
        try:
            current_idx = self.article_ids.index(article_id)
            
            # Вычисляем косинусную схожесть
            similarities = cosine_similarity(
                self.tfidf_matrix[current_idx:current_idx+1], 
                self.tfidf_matrix
            ).flatten()
            
            # Собираем результаты с весами
            results = []
            for i, candidate_id in enumerate(self.article_ids):
                if i == current_idx:  # Пропускаем текущую статью
                    continue
                    
                candidate_data = self.article_data.get(candidate_id)
                if not candidate_data or candidate_data['status'] != 'published':
                    continue
                
                score = similarities[i]
                # Нулевая схожесть не является рекомендацией: такие места
                # заполняются контролируемым fallback из актуальной БД.
                if score <= 0:
                    continue
                
                # Бонус за статьи из той же категории
                if (candidate_data['category_id'] == 
                    self.article_data[article_id]['category_id']):
                    score *= category_weight
                
                results.append((score, candidate_id))
            
            # Сортируем по убыванию схожести и берем топ-N
            results.sort(key=lambda x: x[0], reverse=True)
            return [article_id for score, article_id in results[:top_n]]
            
        except Exception as e:
            logger.error(f"Error getting similar articles: {e}")
            return []
    
    def save(self):
        """Сохранить модель на диск"""
        if not self.is_trained:
            return False
            
        model_dir = os.path.dirname(self.model_path)
        os.makedirs(model_dir, exist_ok=True)

        payload = {
            'vectorizer': self.vectorizer,
            'tfidf_matrix': self.tfidf_matrix,
            'article_ids': self.article_ids,
            'article_data': self.article_data,
            'last_updated': self.last_updated
        }
        temp_path = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=model_dir,
                prefix=".recommendation-model-",
                suffix=".joblib",
                delete=False,
            ) as temp_file:
                temp_path = temp_file.name
            joblib.dump(payload, temp_path)
            os.replace(temp_path, self.model_path)
        finally:
            if temp_path and os.path.exists(temp_path):
                os.unlink(temp_path)

        logger.info(f"Model saved to {self.model_path}")
        return True
    
    def load(self):
        """Загрузить и проверить готовую модель, не изменяя её при ошибке."""
        try:
            if not os.path.exists(self.model_path):
                logger.warning("Model file not found")
                return False
                
            data = joblib.load(self.model_path)
            vectorizer = data['vectorizer']
            matrix = data['tfidf_matrix']
            article_ids = data['article_ids']
            article_data = data['article_data']
            last_updated = data['last_updated']

            if not isinstance(vectorizer, TfidfVectorizer) or not issparse(matrix):
                raise ValueError("Invalid recommendation model components")
            if (
                not isinstance(article_ids, list)
                or not article_ids
                or len(set(article_ids)) != len(article_ids)
                or matrix.shape != (len(article_ids), len(vectorizer.get_feature_names_out()))
                or not isinstance(article_data, dict)
                or any(
                    not isinstance(article_data.get(item_id), dict)
                    or not {'status', 'category_id'}.issubset(article_data[item_id])
                    for item_id in article_ids
                )
                or not isinstance(last_updated, datetime)
            ):
                raise ValueError("Inconsistent recommendation model payload")

            self.vectorizer = vectorizer
            self.tfidf_matrix = matrix
            self.article_ids = article_ids
            self.article_data = article_data
            self.last_updated = last_updated
            self.is_trained = True
            
            logger.info(f"Model loaded from {self.model_path}")
            return True
            
        except Exception as e:
            logger.error(f"Error loading model: {e}")
            return False
    
    def needs_retraining(self, hours=24):
        """Проверить, нужно ли переобучать модель"""
        if not self.last_updated:
            return True
        return (datetime.now() - self.last_updated) > timedelta(hours=hours)
    
    def _preprocess_text(self, text):
        """Предобработка текста"""
        if not text:
            return ""
        # Удаляем HTML теги, специальные символы, приводим к нижнему регистру
        import re
        text = re.sub(r'<[^>]+>', '', str(text))  # Удаляем HTML
        text = re.sub(r'[^\w\s]', ' ', text)      # Удаляем пунктуацию
        return ' '.join(text.lower().split())

# Глобальный инстанс модели
recommendation_model = ArticleRecommendationModel()
