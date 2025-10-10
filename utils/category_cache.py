# utils/category_cache.py
from setting import cache
from components.models.category import Category
from database import db_session  # ← импортируем вашу глобальную сессию


@cache.memoize(timeout=3600)
def get_cached_category_tree():
    """
    Возвращает дерево категорий, кэшируя результат.
    Использует глобальную db_session, но безопасно очищает её.
    """
    try:
        # Получаем данные из БД
        tree = Category.get_all_with_tree(db_session)
        return tree
    finally:
        # ОБЯЗАТЕЛЬНО: очищаем scoped_session для текущего потока
        db_session.remove()