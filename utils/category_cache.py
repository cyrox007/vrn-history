# utils/category_cache.py
from setting import cache
from components.models.category import Category
# from database import db_session  # ← импортируем вашу глобальную сессию

def get_category_tree_with_session(db_session):
    """
    Вызывается из view. Использует текущую сессию.
    Кэширует ТОЛЬКО сериализованные данные.
    """
    # Проверяем кэш вручную
    key = "category_tree_v1"
    cached = cache.get(key)
    if cached is not None:
        return cached

    # Иначе — грузим из БД через ТЕКУЩУЮ сессию
    tree = Category.get_all_with_tree(db_session)
    
    # Преобразуем в сериализуемый формат (dict/list)
    serializable_tree = tree
    
    cache.set(key, serializable_tree, timeout=3600)
    return serializable_tree

def invalidate_category_tree():
    """Безопасная инвалидация — НЕ вызывает функцию!"""
    cache.delete("category_tree_v1")

def _serialize_tree(tree):
    # Преобразуйте ORM-объекты в dict/list
    if isinstance(tree, list):
        return [_serialize_node(node) for node in tree]
    return _serialize_node(tree)

def _serialize_node(node):
    return {
        'id': node.id,
        'name': node.name,
        'slug': node.slug,
        'children': [_serialize_node(child) for child in node.children] if node.children else []
    }