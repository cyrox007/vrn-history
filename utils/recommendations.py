# utils/recommendations.py
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity
import numpy as np

def get_similar_articles(article, all_articles, top_n=5):
    """
    Возвращает топ-N похожих статей
    """
    # Фильтр: только опубликованные, не текущая
    # candidates = [a for a in all_articles if a.id != article.id and a.status == 'published']
    candidates = [a for a in all_articles if a.id != article.id]

    if not candidates:
        return []

    # Сначала — те же категории
    same_category = [a for a in candidates if a.category_id == article.category_id]
    if len(same_category) >= top_n:
        return same_category[:top_n]

    # Добавляем похожие по заголовку
    titles = [article.title] + [a.title for a in candidates]
    vectorizer = TfidfVectorizer(ngram_range=(1, 2), stop_words=['и', 'в', 'на', 'с', 'у', 'к'])
    tfidf_matrix = vectorizer.fit_transform(titles)

    # Сравниваем с текущей статьёй
    cosine_sim = cosine_similarity(tfidf_matrix[0:1], tfidf_matrix[1:]).flatten()
    similar_indices = np.argsort(cosine_sim)[-top_n:][::-1]

    return [candidates[i] for i in similar_indices]