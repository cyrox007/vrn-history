import os
from whoosh.index import create_in, open_dir
from whoosh.fields import Schema, TEXT, ID, DATETIME
from whoosh.analysis import NgramWordAnalyzer, StandardAnalyzer
from whoosh.qparser import MultifieldParser
from pymorphy2 import MorphAnalyzer
import re

# --- Морфологический анализатор ---
morph = MorphAnalyzer()

# --- Схема индекса ---
schema = Schema(
    id=ID(stored=True, unique=True),
    slug=ID(stored=True),  # ← для генерации URL
    title=TEXT(stored=True, analyzer=NgramWordAnalyzer(minsize=2, maxsize=4)),
    content=TEXT(stored=True, analyzer=NgramWordAnalyzer(minsize=3, maxsize=5)),
    author=TEXT(stored=True, analyzer=StandardAnalyzer()),
    category=TEXT(stored=True, analyzer=StandardAnalyzer()),
    created_at=DATETIME(stored=True)
)

# --- Путь к индексу ---
INDEX_DIR = "search/index"

def get_index():
    if not os.path.exists(INDEX_DIR):
        os.makedirs(INDEX_DIR)
        return create_in(INDEX_DIR, schema)
    return open_dir(INDEX_DIR)

def normalize_query(query):
    """Приводит слова в запросе к нормальной форме (лемматизация)"""
    words = re.findall(r'\w+', query.lower())
    normalized = []
    for word in words:
        parsed = morph.parse(word)[0]
        # Используем нормальную форму
        normalized.append(parsed.normal_form)
    return " ".join(normalized)

def add_article_to_index(article):
    """Добавить или обновить статью в индексе"""
    idx = get_index()
    writer = idx.writer()

    # Удаляем старую версию
    writer.delete_by_term("id", str(article.id))

    # Получаем имя автора (username или user_data)
    if article.author:
        if article.author.user_data and article.author.user_data.get("firstname"):
            firstname = article.author.user_data.get("firstname", "")
            surname = article.author.user_data.get("surname", "")
            author_name = f"{surname} {firstname}".strip()
        else:
            author_name = article.author.username
    else:
        author_name = ""

    # Добавляем документ
    writer.add_document(
        id=str(article.id),
        slug=article.slug,  # ← сохраняем slug
        title=article.title,
        content=article.content,
        author=author_name,
        category=article.category.name if article.category else "",
        created_at=article.created_at
    )
    writer.commit()

def search_articles(query, limit=50):
    """Поиск по статьям с морфологией и поддержкой частичных совпадений"""
    idx = get_index()
    with idx.searcher() as searcher:
        # Нормализуем запрос
        normalized_query = normalize_query(query)

        # Используем NgramWordAnalyzer для поиска по частям слов
        parser = MultifieldParser(
            ["title", "content"],  # ← ищем только по title и content
            schema=idx.schema
        )
        whoosh_query = parser.parse(normalized_query)
        results = searcher.search(whoosh_query, limit=limit)

        return [dict(hit) for hit in results]

def rebuild_index(db_session, Article):
    """Перестроить индекс по всем опубликованным статьям"""
    from sqlalchemy import text

    if os.path.exists(INDEX_DIR):
        import shutil
        shutil.rmtree(INDEX_DIR)

    idx = get_index()
    writer = idx.writer()

    articles = db_session.query(Article).filter(
        text("status = 'published'")
    ).all()

    for article in articles:
        add_article_to_index(article)  # ← используем общую логику

    print(f"[Search] Индекс перестроен: {len(articles)} статей")

def delete_article_from_index(article_id: str):
    """Удалить статью из поискового индекса по ID"""
    idx = get_index()
    writer = idx.writer()
    writer.delete_by_term("id", article_id)
    writer.commit()

def bulk_index_articles(articles):
    idx = get_index()
    writer = idx.writer()

    for article in articles:
        # Удаляем старую версию
        writer.delete_by_term("id", str(article.id))

        # Подготавливаем данные
        author_name = ""
        if article.author:
            ud = article.author.user_data or {}
            firstname = ud.get("firstname", "")
            surname = ud.get("surname", "")
            author_name = f"{surname} {firstname}".strip() or article.author.username

        writer.add_document(
            id=str(article.id),
            slug=article.slug,
            title=article.title or "",
            content=article.content or "",
            author=author_name,
            category=article.category.name if article.category else "",
            created_at=article.created_at
        )

    writer.commit(optimize=True)