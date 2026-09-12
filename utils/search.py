import os
import re
import shutil
import tempfile
import uuid
from threading import Lock

from bs4 import BeautifulSoup
from pymorphy3 import MorphAnalyzer
from sqlalchemy.orm import joinedload
from whoosh.analysis import NgramWordAnalyzer, StandardAnalyzer
from whoosh.fields import DATETIME, ID, TEXT, Schema
from whoosh.index import EmptyIndexError, create_in, exists_in, open_dir
from whoosh.qparser import MultifieldParser, OrGroup

from setting import config


morph = MorphAnalyzer()
INDEX_DIR = os.getenv("SEARCH_INDEX_DIR", os.path.join(config.BASE_DIR, "search", "index"))
_index_lock = Lock()


schema = Schema(
    id=ID(stored=True, unique=True),
    slug=ID(stored=True),
    category_slug=ID(stored=True),
    title=TEXT(stored=True, analyzer=NgramWordAnalyzer(minsize=2, maxsize=4)),
    content=TEXT(stored=False, analyzer=NgramWordAnalyzer(minsize=3, maxsize=5)),
    normalized_title=TEXT(stored=False, analyzer=StandardAnalyzer()),
    normalized_content=TEXT(stored=False, analyzer=StandardAnalyzer()),
    author=TEXT(stored=True, analyzer=StandardAnalyzer()),
    category=TEXT(stored=True, analyzer=StandardAnalyzer()),
    created_at=DATETIME(stored=True),
)


def normalize_text(value):
    """Remove HTML and convert Russian words to their dictionary forms."""
    if not value:
        return ""
    plain_text = BeautifulSoup(value, "html.parser").get_text(" ")
    words = re.findall(r"[A-Za-zА-Яа-яЁё0-9-]+", plain_text.lower())
    return " ".join(morph.parse(word)[0].normal_form for word in words)


def normalize_query(query):
    return normalize_text(query)


def _schema_is_current(idx):
    return all(field_name in idx.schema.names() for field_name in schema.names())


def get_index():
    os.makedirs(INDEX_DIR, exist_ok=True)
    try:
        idx = open_dir(INDEX_DIR) if exists_in(INDEX_DIR) else create_in(INDEX_DIR, schema)
    except EmptyIndexError:
        idx = create_in(INDEX_DIR, schema)

    # A Whoosh schema is persisted. Recreate indexes made by an older app version.
    if not _schema_is_current(idx):
        shutil.rmtree(INDEX_DIR)
        os.makedirs(INDEX_DIR, exist_ok=True)
        idx = create_in(INDEX_DIR, schema)
    return idx


def _author_name(article):
    if not article.author:
        return ""
    user_data = article.author.user_data or {}
    full_name = f"{user_data.get('surname', '')} {user_data.get('firstname', '')}".strip()
    return full_name or article.author.username


def _write_article(writer, article):
    writer.update_document(
        id=str(article.id),
        slug=article.slug or "",
        category_slug=article.category.slug if article.category else "",
        title=article.title or "",
        content=article.content or "",
        normalized_title=normalize_text(article.title),
        normalized_content=normalize_text(article.content),
        author=_author_name(article),
        category=article.category.name if article.category else "",
        created_at=article.created_at,
    )


def add_article_to_index(article):
    with _index_lock:
        writer = get_index().writer()
        try:
            _write_article(writer, article)
            writer.commit()
        except Exception:
            writer.cancel()
            raise


def ensure_index(db_session, Article):
    """Rebuild a missing/incomplete index from the published rows in the database."""
    published_count = db_session.query(Article).filter(Article.status == "published").count()
    idx = get_index()
    with idx.searcher() as searcher:
        indexed_count = searcher.doc_count()
    if indexed_count != published_count:
        rebuild_index(db_session, Article)


def search_articles(query, limit=50, db_session=None, Article=None):
    """Search inflected Russian forms and partial words in published articles."""
    if db_session is not None and Article is not None:
        ensure_index(db_session, Article)

    idx = get_index()
    normalized_query = normalize_query(query)
    if not normalized_query:
        return []

    with idx.searcher() as searcher:
        parser = MultifieldParser(
            ["normalized_title", "normalized_content", "title", "content"],
            schema=idx.schema,
            group=OrGroup,
        )
        results = searcher.search(parser.parse(normalized_query), limit=limit)
        return [dict(hit) for hit in results]


def rebuild_index(db_session, Article):
    articles = (
        db_session.query(Article)
        .options(joinedload(Article.author), joinedload(Article.category))
        .filter(Article.status == "published")
        .all()
    )
    parent_dir = os.path.dirname(INDEX_DIR)
    os.makedirs(parent_dir, exist_ok=True)
    staging_dir = tempfile.mkdtemp(prefix=".index-build-", dir=parent_dir)
    backup_dir = f"{INDEX_DIR}.backup-{uuid.uuid4().hex}"

    try:
        idx = create_in(staging_dir, schema)
        writer = idx.writer()
        try:
            for article in articles:
                _write_article(writer, article)
            writer.commit(optimize=True)
        except Exception:
            writer.cancel()
            raise

        # Поиск продолжает работать со старым индексом, пока новый полностью
        # не построен. Замена директорий выполняется под общим локом.
        with _index_lock:
            if os.path.exists(INDEX_DIR):
                os.replace(INDEX_DIR, backup_dir)
            try:
                os.replace(staging_dir, INDEX_DIR)
            except Exception:
                if os.path.exists(backup_dir) and not os.path.exists(INDEX_DIR):
                    os.replace(backup_dir, INDEX_DIR)
                raise

        if os.path.exists(backup_dir):
            shutil.rmtree(backup_dir)
    finally:
        if os.path.exists(staging_dir):
            shutil.rmtree(staging_dir)

    return len(articles)


def delete_article_from_index(article_id):
    with _index_lock:
        writer = get_index().writer()
        try:
            writer.delete_by_term("id", str(article_id))
            writer.commit()
        except Exception:
            writer.cancel()
            raise


def bulk_index_articles(articles):
    with _index_lock:
        idx = get_index()
        writer = idx.writer()
        try:
            for article in articles:
                _write_article(writer, article)
            writer.commit(optimize=True)
        except Exception:
            writer.cancel()
            raise
